"""Console orchestrator for AgentDeck v1.0.0."""

from __future__ import annotations

import copy
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from ..monitors.base import Monitor

from .base import Game, Player, Spectator
from .conversation import ConversationManager
from .configuration import (
    ConfigurationError,
    execution_configuration,
    ordering_conflict,
    roster_diagnostics,
    validate_batch_numbers,
    validate_seed,
)
from .event_factory import EventFactory
from .event_bus import EventBus
from .game_event_emitter import GameEventEmitter
from .logging import AgentDeckLogger
from .match_runtime import MatchRuntime
from .provider_call_journal import (
    ProviderCallJournal,
    create_provider_call_journal,
    validate_provider_call_journal,
)
from .recorder import Recorder
from .session import AgentDeckConfig, ConclusionPolicy, SessionContext
from .secrets import credential_values, redact
from ..utils.outcome import outcome_label, validate_team_outcomes
from .types import (
    ActionParseError,
    ActionResult,
    Event,
    EventType,
    GameStatus,
    HandshakeContext,
    MatchArtifact,
    PlayerResponseUnavailableError,
    ParseFailurePolicy,
    ProviderResponseProjectionError,
)
from .types import MatchContext as PlayerMatchContext
from .types import (
    MatchResult,
    RandomGenerator,
    TurnContext,
)

__all__ = ["BatchStoppedError", "Console", "SessionState", "HandshakeRejectedError"]


class BatchStoppedError(RuntimeError):
    """Declared batch policy stopped progression after a canonical Match."""

    def __init__(
        self,
        *,
        outcome: str,
        match_id: str,
        completed_matches: int,
        planned_matches: int,
    ) -> None:
        self.outcome = outcome
        self.match_id = match_id
        self.completed_matches = completed_matches
        self.planned_matches = planned_matches
        super().__init__(
            "Batch stopped after canonical Match "
            f"{match_id!r} ended with outcome {outcome!r} "
            f"({completed_matches}/{planned_matches} slots resolved)"
        )


class HandshakeRejectedError(RuntimeError):
    """Internal signal carrying one rejected handshake into Match finalization."""

    def __init__(
        self,
        *,
        player_name: str,
        reason: Optional[str],
        abort_state: Dict[str, Any],
    ) -> None:
        self.player_name = player_name
        self.reason = reason or "Handshake rejected"
        self.abort_state = copy.deepcopy(abort_state)
        super().__init__(f"Player {player_name} rejected handshake: {self.reason}")


class HandshakeUnavailableError(RuntimeError):
    """Internal signal carrying response unavailability into Match finalization."""

    def __init__(
        self,
        *,
        error: PlayerResponseUnavailableError,
        abort_state: Dict[str, Any],
    ) -> None:
        self.error = error
        self.abort_state = copy.deepcopy(abort_state)
        super().__init__(str(error))


class ParallelExecutionError(RuntimeError):
    """
    Raised when parallel execution cannot proceed due to cloning failures.

    Per SPEC-PARALLEL v1.0.0 §8, this occurs when deepcopy fails for game
    or player objects (e.g., non-serializable state like database handles,
    sockets, thread locks).

    Solutions:
    1. Set concurrency=1 to disable parallel execution
    2. Ensure objects avoid non-serializable state
    3. (Future) Implement custom cloning support when available
    """


@dataclass
class SessionState:
    """Resolved session metadata for console lifecycle management."""

    config: AgentDeckConfig
    session_id: str
    seed: int
    started_at: float
    log_directory: str
    record_directory: str
    log_file_levels: List[Any] = field(default_factory=list)
    finished_at: Optional[float] = None

    @property
    def duration(self) -> Optional[float]:
        if self.finished_at is None:
            return None
        return self.finished_at - self.started_at


@dataclass
class BatchContext:
    """Runtime metadata tracked for a single batch run."""

    batch_id: str
    seed: Optional[int]
    started_at: float
    match_results: List[MatchResult] = field(default_factory=list)
    seed_source: str = "unknown"


@dataclass
class MatchExecutionContext:
    """
    Execution metadata for a single match (lightweight tracking).

    Note: This is NOT the same as MatchRuntime (infrastructure context).
    MatchRuntime provides infrastructure API (emit_event, record_turn, etc.).
    MatchExecutionContext just tracks metadata during match execution.
    """

    match_id: str
    seed: Optional[int]
    rng: RandomGenerator
    started_at: float
    events: List[Event] = field(default_factory=list)
    handshake_completed: bool = False
    truncated_by_max_turns: bool = False
    player_summaries: List[Dict[str, Any]] = field(default_factory=list)
    infrastructure: Optional[MatchRuntime] = field(default=None, repr=False)


@dataclass
class _ExecutionSnapshot:
    """Observed match context retained only to finalize unexpected failures."""

    game: Game
    players: List[Player]
    runtime: MatchExecutionContext
    batch: BatchContext
    player_order: List[int]
    order_source: str
    first_player: Dict[str, Any]
    cost_baseline: Dict[str, Dict[str, Any]]
    initial_state: Dict[str, Any] = field(default_factory=dict)
    terminal_state: Optional[Dict[str, Any]] = None
    terminal_winner: Optional[str] = None
    terminal_team_outcomes: Dict[str, str] = field(default_factory=dict)


def _status_team_outcomes(status: GameStatus, state: Dict[str, Any]) -> Dict[str, str]:
    """Validate declared results against the Game's actual public formation."""
    outcomes = validate_team_outcomes(
        status.team_outcomes, winner=status.winner, is_over=status.is_over
    )
    if outcomes:
        teams = state.get("teams")
        if not isinstance(teams, list) or any(
            not isinstance(team, dict)
            or not isinstance(team.get("id"), str)
            or not team["id"].strip()
            for team in teams
        ):
            raise ValueError("team_outcomes requires canonical state['teams'] descriptions")
        declared = [team["id"] for team in teams]
        if len(declared) != len(set(declared)):
            raise ValueError("Canonical state['teams'] contains duplicate team IDs")
        unknown = set(outcomes) - set(declared)
        if unknown:
            raise ValueError(f"team_outcomes references undeclared team IDs: {sorted(unknown)}")
    return outcomes


def _recorded_execution_counts(events):
    """Count decisions and numbered turns without mechanic-private state."""
    decisions = [
        e
        for e in events
        if getattr(e, "type", None) in (EventType.GAMEPLAY, EventType.GAMEPLAY.value)
    ]
    numbers = [e.data.get("turn_context", {}).get("turn_number") for e in decisions]
    turns = (
        len(set(numbers))
        if all(isinstance(n, int) and not isinstance(n, bool) for n in numbers)
        else None
    )
    return {"decision_count": len(decisions), "turns": turns}


def _player_cost_snapshot(player: Player) -> Dict[str, Any]:
    """Capture cumulative accounting without treating an unavailable total as zero."""
    total = getattr(player, "total_cost", 0.0)
    return {
        "total_cost": total,
        "known_total_cost": getattr(
            player, "known_total_cost", total if total is not None else 0.0
        ),
        "unknown_cost_calls": getattr(player, "_unknown_cost_calls", None),
    }


def _entropy_seed() -> int:
    """Generate a random seed from system entropy."""
    return RandomGenerator().fork(time.time()).seed or int(
        time.time() * 1000
    )  # pragma: no cover - fallback


def _format_match_outcome(winner: Optional[str], metadata=None) -> str:
    """Format a match outcome string for conclusion events."""
    if winner is None:
        return outcome_label(winner, metadata)
    return f"{winner} won the match."


def _capture_player_summaries(players: List[Player]) -> List[Dict[str, Any]]:
    """Preserve the descriptors observed at Match start for every replay path."""
    secrets = tuple(
        value for player in players for value in getattr(player, "_credential_values", ())
    )
    return redact(copy.deepcopy([player.get_summary() for player in players]), secrets)


def _resolve_concluding_players(
    policy: "ConclusionPolicy", players: List[Player], winner: Optional[str]
) -> List[Player]:
    """Select players who should conclude based on policy."""
    if policy is None or not policy.enabled:
        return []

    mode = policy.mode
    if mode == "all":
        return list(players)
    if mode == "winner":
        return [p for p in players if winner and p.name == winner]
    if mode == "loser":
        return [p for p in players if winner and p.name != winner]
    if mode == "specific":
        if not policy.player:
            raise ValueError("ConclusionPolicy.player is required when mode == 'specific'")
        return [p for p in players if p.name == policy.player]

    raise ValueError(f"Unknown ConclusionPolicy.mode '{mode}'")


def _require_conclusion_prompt_payload(player: Player, prompt_payload: Dict[str, Any]) -> None:
    """Ensure conclusion prompt metadata exists for lifecycle event emission."""
    prompt_text = prompt_payload.get("prompt_text")
    prompt_blocks = prompt_payload.get("prompt_blocks")
    if not prompt_text or prompt_blocks is None or not isinstance(prompt_blocks, list):
        raise RuntimeError(
            f"Player '{player.name}' conclusion missing prompt metadata. "
            "Ensure Player.conclude() calls _record_exchange(..., phase='conclusion') "
            "or disable conclusions via AgentDeckConfig(conclusion=ConclusionPolicy(enabled=False))."
        )


class _MatchWorker:
    """
    Internal worker for isolated match execution (SPEC-PARALLEL v1.0.0 §5).

    Deep-copies game and players, executes match with isolated event bus,
    and returns MatchArtifact containing result + captured events for replay.

    Thread-safe: Does NOT mutate parent Console state. Uses extracted helpers
    and own local state for match execution.

    Used by both sequential and parallel execution paths to ensure consistent
    isolation semantics.
    """

    def __init__(
        self,
        game: Game,
        players: List[Player],
        console: "Console",
        match_index: int,
        seed: Optional[int],
        batch_ctx: BatchContext,
        previous_match_result: Optional[MatchResult] = None,
        emit_worker_events: bool = False,
    ):
        """
        Initialize worker with deep-copied game and players.

        Args:
            game: Game instance to clone
            players: Player instances to clone
            console: Parent Console instance (for config + helper access only)
            match_index: Match index within batch (for MatchArtifact)
            seed: Seed for this match (derived by scheduler)
            batch_ctx: Batch context metadata
            previous_match_result: Previous match result (for player ordering hook)
            emit_worker_events: If True, emit CONSOLE_WORKER_START/COMPLETE events
                              (only set by _run_parallel, not _run_sequential)

        Raises:
            ParallelExecutionError: If deep-copy fails for game or players
        """
        self.match_index = match_index
        self.seed = seed
        self.batch_ctx = batch_ctx
        self.previous_match_result = previous_match_result
        self.console = console
        self.emit_worker_events = emit_worker_events

        # Deep-copy game and players for isolation
        try:
            self.game = copy.deepcopy(game)
        except Exception as exc:
            raise ParallelExecutionError(
                f"Failed to clone {game.__class__.__name__} for parallel execution.\n\n"
                f"Error: {exc}\n\n"
                f"Solutions:\n"
                f"  1. Set concurrency=1 to disable parallel execution.\n"
                f"  2. Ensure {game.__class__.__name__} avoids non-serializable state "
                f"(database handles, sockets, thread locks).\n"
                f"  3. (Future) Implement custom cloning support when available."
            ) from exc

        self.players: List[Player] = []
        for player in players:
            try:
                cloned_player = player.clone()
            except Exception as exc:
                player_name = getattr(player, "__class__", type(player)).__name__
                raise ParallelExecutionError(
                    f"Failed to clone {player_name} for parallel execution.\n\n"
                    f"Error: {exc}\n\n"
                    f"Solutions:\n"
                    f"  1. Set concurrency=1 to disable parallel execution.\n"
                    f"  2. Ensure {player_name} avoids non-serializable state "
                    f"(database handles, sockets, thread locks).\n"
                    f"  3. Override Player.clone() to construct a fresh instance with "
                    f"serializable configuration."
                ) from exc

            # Ensure runtime bindings are cleared even if subclass forgot
            if hasattr(cloned_player, "conversation_manager"):
                cloned_player.conversation_manager = None
            if hasattr(cloned_player, "logger"):
                cloned_player.logger = None
            if hasattr(cloned_player, "provider_call_journal"):
                cloned_player.provider_call_journal = None

            self.players.append(cloned_player)

        # Create isolated EventBus scoped to this worker execution
        self.event_bus = EventBus(session_id=console.session_state.session_id)

        # Capture replay-ready events (with original Player/Game objects + context for spectators)
        self.replay_events: List[tuple[EventType, Dict[str, Any], Dict[str, Any]]] = []

        # MatchRuntime-facing attributes (mirrors Console surface expected by TurnLoop)
        self.logger = console.logger
        self.first_player_info: Optional[Dict[str, Any]] = None
        self._retry_budget: Dict[str, bool] = {}
        self._current_phase_index: Optional[int] = None
        self._active_runtime_events: Optional[List[Event]] = None
        self._execution_snapshot: Optional[_ExecutionSnapshot] = None
        self.error_artifact: Optional[MatchArtifact] = None
        self.batch_terminal_error: Optional[Exception] = None
        self.metric_baselines = {
            player.name: {
                **_player_cost_snapshot(player),
                "total_tokens": getattr(player, "total_tokens", 0),
                "response_times": len(getattr(player, "response_times", [])),
            }
            for player in self.players
        }

    def run(self) -> MatchArtifact:
        """Preserve already observed Match facts before an exception escapes."""
        try:
            return self._run_match()
        except (Exception, KeyboardInterrupt) as exc:
            snapshot = self._execution_snapshot
            if snapshot is not None:
                result = self.console._execution_error_result(snapshot, exc)
                if result is not None:
                    self._dispatch_event(
                        EventType.MATCH_END, events=snapshot.runtime.events, result=result
                    )
                    result.events = list(snapshot.runtime.events)
                    self.error_artifact = MatchArtifact(
                        self.match_index,
                        result,
                        list(snapshot.runtime.events),
                        list(self.replay_events),
                    )
            raise

    def _run_match(self) -> MatchArtifact:
        """
        Execute match with isolated state and return artifact.

        Returns:
            MatchArtifact: Contains match_index, result, and captured events

        Thread-safe: Fully isolated execution. Does NOT access Console instance
        state. Uses only Console's stateless helper methods.

        Note: CONSOLE_WORKER_START event is emitted only in parallel mode
        (when emit_worker_events=True). Sequential fallback does NOT emit
        worker events per SPEC-MONITOR §6.2 EM5.
        """
        # Emit CONSOLE_WORKER_START if in parallel mode (SPEC-MONITOR §6.2 EM5)
        if self.emit_worker_events:
            self.console._emit_console_event(
                EventType.CONSOLE_WORKER_START,
                {
                    "worker_id": self.match_index,
                    "match_index": self.match_index,
                    "seed": self.seed,
                    "started_at": time.time(),
                },
            )

        # Create isolated match runtime
        runtime = self._create_match_runtime()
        self._active_runtime_events = runtime.events
        self.first_player_info = None

        # Determine player order using Console's extracted helper
        ordered_players, player_order, player_order_source, first_player, cost_baseline = (
            self.console._determine_player_order_and_baseline(
                self.game,
                self.players,
                runtime,
                self.previous_match_result,
                match_index=self.match_index,
            )
        )

        player_names = [player.name for player in ordered_players]
        self._execution_snapshot = _ExecutionSnapshot(
            self.game,
            ordered_players,
            runtime,
            self.batch_ctx,
            player_order,
            player_order_source,
            first_player,
            cost_baseline,
        )

        # Update isolated event bus context
        self.event_bus.update_context(
            match_id=runtime.match_id, batch_id=self.batch_ctx.batch_id, phase_index=None
        )

        # Prepare players, run setup + handshake, emit MATCH_START
        self._prepare_players(ordered_players)

        infra_runtime = self._create_infrastructure_runtime(runtime)

        setup_events = []
        match_opened = False

        def dispatch_game_event(event_type, **payload):
            if match_opened:
                infra_runtime.emit_event(event_type, **payload)
            else:
                setup_events.append((event_type, copy.deepcopy(payload)))

        temp_emitter = GameEventEmitter(
            self.event_bus, runtime.match_id, dispatch=dispatch_game_event
        )
        temp_factory = EventFactory(runtime.match_id)
        self.game.bind_event_factory(temp_factory)
        self.game.bind_event_emitter(temp_emitter)
        try:
            # Complete provider-free setup before opening the canonical Match envelope.
            setup_rng = infra_runtime.fork_rng("setup")
            assert setup_rng.seed is not None
            state = self.game.setup(player_names, seed=setup_rng.seed)
            if not isinstance(state, dict):
                raise TypeError(
                    f"{self.game.__class__.__name__}.setup() must return a dict, got {type(state).__name__}"
                )
            state.setdefault("_turn_count", 1)
            state["_first_player_idx"] = 0
            self._execution_snapshot.initial_state = copy.deepcopy(state)
            infra_runtime.validate_state(state)
            for player in ordered_players:
                if hasattr(player, "controller") and hasattr(player.controller, "bind_game"):
                    player.controller.bind_game(self.game)

            runtime.player_summaries = _capture_player_summaries(ordered_players)
            assert runtime.seed is not None
            self._dispatch_event(
                EventType.MATCH_START,
                events=runtime.events,
                game=self.game,
                execution_config=self.console._execution_configuration(),
                players=ordered_players,
                player_summaries=runtime.player_summaries,
                match_id=runtime.match_id,
                seed=runtime.seed,
                player_names=player_names,
                player_order=player_order,
                player_order_source=player_order_source,
                first_player=first_player,
                fairness_policy=self.console._build_fairness_policy_metadata(
                    match_index=self.match_index,
                    player_order=player_order,
                    first_player=first_player,
                ),
                execution_configuration=execution_configuration(
                    game=self.game,
                    players=ordered_players,
                    config=self.console._config,
                    seed=runtime.seed,
                    seed_source=self.batch_ctx.seed_source,
                    base_seed=self.batch_ctx.seed,
                    match_index=self.match_index,
                    player_order=player_order,
                    player_order_source=player_order_source,
                    preparation=self.console._prepared_configuration,
                    producer=self.console._session_context._producer,
                ),
                **self.console._preparation_identity(),
            )

            match_opened = True
            for setup_event_type, setup_payload in setup_events:
                infra_runtime.emit_event(setup_event_type, **setup_payload)
            setup_events.clear()

            try:
                state = self._run_handshake(ordered_players, runtime, infra_runtime, state)
            except HandshakeRejectedError as rejection:
                match_result = self.console._build_handshake_rejected_result(
                    game=self.game,
                    ordered_players=ordered_players,
                    player_names=player_names,
                    player_order=player_order,
                    player_order_source=player_order_source,
                    first_player=first_player,
                    cost_baseline=cost_baseline,
                    runtime=runtime,
                    batch_ctx=self.batch_ctx,
                    rejection=rejection,
                )
                self._dispatch_event(
                    EventType.MATCH_END,
                    events=runtime.events,
                    result=match_result,
                )
                match_result.events = list(runtime.events)
                self.event_bus.clear_context("match_id", "phase_index")
                return MatchArtifact(
                    match_index=self.match_index,
                    result=match_result,
                    events=list(runtime.events),
                    replay_events=list(self.replay_events),
                )
            except HandshakeUnavailableError as unavailability:
                match_result = self.console._build_handshake_unavailable_result(
                    game=self.game,
                    ordered_players=ordered_players,
                    player_names=player_names,
                    player_order=player_order,
                    player_order_source=player_order_source,
                    first_player=first_player,
                    cost_baseline=cost_baseline,
                    runtime=runtime,
                    batch_ctx=self.batch_ctx,
                    unavailability=unavailability,
                )
                self._dispatch_event(
                    EventType.MATCH_END,
                    events=runtime.events,
                    result=match_result,
                )
                match_result.events = list(runtime.events)
                self.event_bus.clear_context("match_id", "phase_index")
                return MatchArtifact(
                    match_index=self.match_index,
                    result=match_result,
                    events=list(runtime.events),
                    replay_events=list(self.replay_events),
                )

            self._execution_snapshot.initial_state = copy.deepcopy(state)
            infra_runtime.initial_state = state
            infra_runtime.validate_state(state)
        finally:
            self.game.bind_event_factory(None)
            self.game.bind_event_emitter(None)
            temp_emitter.clear_phase_index()

        from .types import MatchAbortedError, MatchForfeitedError

        try:
            from .mechanics.turn_based import TurnResult

            result = self.game.run(infra_runtime, ordered_players)
            if isinstance(result, TurnResult):
                final_state = result.final_state
                truncated = result.truncated_by_max_turns
            else:
                final_state, _, truncated = result

            turn_count = final_state.get("_turn_count", 0)
            runtime.truncated_by_max_turns = truncated

            # Compute status and duration (normal completion)
            status = self._safe_status(final_state)
            match_duration = time.time() - runtime.started_at
            resolved_first_player = self.console._resolve_first_player_metadata(
                first_player,
                ordered_players,
                player_order,
                selected_first_player=self.first_player_info,
            )

            metadata = self.console._build_match_metadata(
                self.game,
                player_names,
                player_order,
                player_order_source,
                resolved_first_player,
                match_duration,
                runtime,
                truncated,
                turn_count,
                {},
                0.0,
                self.batch_ctx,
            )

            if infra_runtime.mechanic == "simultaneous" and not status.is_over and not truncated:
                metadata["outcome"] = "incomplete"
            team_outcomes = _status_team_outcomes(status, final_state)
            if team_outcomes:
                metadata["team_outcomes"] = team_outcomes

            match_result = MatchResult(
                winner=status.winner,
                final_state=copy.deepcopy(final_state),
                events=list(runtime.events),
                seed=runtime.seed,
                metadata=metadata,
            )

            if status.is_over:
                self._execution_snapshot.terminal_state = copy.deepcopy(final_state)
                self._execution_snapshot.terminal_winner = status.winner
                self._execution_snapshot.terminal_team_outcomes = dict(team_outcomes)

            # Run conclusion and emit MATCH_END (normal completion)
            self._run_conclusion(ordered_players, match_result, runtime)

            # Recompute per-player API cost deltas after conclusions to include reflection spend
            match_result.metadata.update(
                self.console._compute_cost_metadata(ordered_players, cost_baseline)
            )

            self._dispatch_event(
                EventType.MATCH_END,
                events=runtime.events,
                result=match_result,
            )
            match_result.events = list(runtime.events)

        except MatchAbortedError as abort_error:
            self.batch_terminal_error = abort_error
            # PF4: Match aborted due to parse failure - emit MATCH_END with aborted metadata
            match_duration = time.time() - runtime.started_at

            # Use actual state at point of abort (attached by mechanic via exception)
            abort_state = getattr(abort_error, "abort_state", {})

            # Get turn number safely (tolerate None turn_context)
            abort_turn = abort_error.turn_context.turn_number if abort_error.turn_context else 0
            resolved_first_player = self.console._resolve_first_player_metadata(
                first_player,
                ordered_players,
                player_order,
                selected_first_player=self.first_player_info,
            )

            # Build metadata with abort information
            metadata = self.console._build_match_metadata(
                self.game,
                player_names,
                player_order,
                player_order_source,
                resolved_first_player,
                match_duration,
                runtime,
                False,
                abort_turn,
                {},
                0.0,
                self.batch_ctx,
            )

            # Add abort-specific metadata (PF4)
            metadata["outcome"] = "aborted"
            metadata["abort_reason"] = "parse_failure"
            metadata["failing_player"] = abort_error.player_name
            metadata["policy"] = abort_error.policy.value
            metadata["abort_turn"] = abort_turn

            # Serialize turn context for reconstruction
            if abort_error.turn_context is not None:
                metadata["abort_turn_context"] = {
                    "match_id": abort_error.turn_context.match_id,
                    "turn_number": abort_error.turn_context.turn_number,
                    "phase_index": abort_error.turn_context.phase_index,
                    "player": abort_error.turn_context.player,
                    "started_at": abort_error.turn_context.started_at,
                    "duration": abort_error.turn_context.duration,
                    "rng_seed": abort_error.turn_context.rng_seed,
                    "rng_label": abort_error.turn_context.rng_label,
                }

            # Serialize parse error details
            metadata["parse_error"] = {
                "success": abort_error.parse_error.parse_result.success,
                "error": abort_error.parse_error.parse_result.error,
                "raw_response": abort_error.parse_error.parse_result.raw_response,
                "reasoning": abort_error.parse_error.parse_result.reasoning,
                "metadata": copy.deepcopy(abort_error.parse_error.parse_result.metadata),
                "candidates": abort_error.parse_error.parse_result.metadata.get("candidates", []),
            }

            # Compute per-player API costs up to point of abort
            metadata.update(self.console._compute_cost_metadata(ordered_players, cost_baseline))

            # Create MatchResult with aborted metadata (PF4)
            match_result = MatchResult(
                winner=None,  # No winner for aborted matches
                final_state=copy.deepcopy(abort_state),
                events=list(runtime.events),
                seed=runtime.seed,
                metadata=metadata,
            )

            # Emit MATCH_END event with aborted result (PF4 requirement)
            self._dispatch_event(
                EventType.MATCH_END,
                events=runtime.events,
                result=match_result,
            )
            match_result.events = list(runtime.events)

            # Clear context
            self.event_bus.clear_context("match_id", "phase_index")

            # Return artifact with aborted match result (PF4: must record partial match)
            # Caller will check metadata["outcome"]=="aborted" and re-raise MatchAbortedError
            return MatchArtifact(
                match_index=self.match_index,
                result=match_result,
                events=list(runtime.events),  # Sanitized for recording
                replay_events=list(self.replay_events),  # Original objects for spectator replay
            )

        except MatchForfeitedError as forfeit_error:
            # FORFEIT policy: Match ends with winner determined
            match_duration = time.time() - runtime.started_at

            # Use actual state at point of forfeit (attached by mechanic via exception)
            forfeit_state = getattr(forfeit_error, "forfeit_state", {})

            # Get turn number safely (tolerate None turn_context)
            forfeit_turn = (
                forfeit_error.turn_context.turn_number if forfeit_error.turn_context else 0
            )
            resolved_first_player = self.console._resolve_first_player_metadata(
                first_player,
                ordered_players,
                player_order,
                selected_first_player=self.first_player_info,
            )

            # Build metadata with forfeit information
            metadata = self.console._build_match_metadata(
                self.game,
                player_names,
                player_order,
                player_order_source,
                resolved_first_player,
                match_duration,
                runtime,
                False,
                forfeit_turn,
                {},
                0.0,
                self.batch_ctx,
            )

            # Add forfeit-specific metadata
            metadata["outcome"] = "forfeit"
            metadata["forfeit_reason"] = "parse_failure"
            metadata["forfeiting_player"] = forfeit_error.player_name
            metadata["policy"] = forfeit_error.policy.value

            # Serialize turn context for reconstruction
            if forfeit_error.turn_context is not None:
                metadata["forfeit_turn"] = forfeit_error.turn_context.turn_number
                metadata["forfeit_turn_context"] = {
                    "match_id": forfeit_error.turn_context.match_id,
                    "turn_number": forfeit_error.turn_context.turn_number,
                    "phase_index": forfeit_error.turn_context.phase_index,
                    "player": forfeit_error.turn_context.player,
                    "started_at": forfeit_error.turn_context.started_at,
                    "duration": forfeit_error.turn_context.duration,
                    "rng_seed": forfeit_error.turn_context.rng_seed,
                    "rng_label": forfeit_error.turn_context.rng_label,
                }
            else:
                metadata["forfeit_turn"] = None

            # Serialize parse error details (include reasoning + full metadata)
            metadata["parse_error"] = {
                "success": forfeit_error.parse_error.parse_result.success,
                "error": forfeit_error.parse_error.parse_result.error,
                "raw_response": forfeit_error.parse_error.parse_result.raw_response,
                "reasoning": forfeit_error.parse_error.parse_result.reasoning,
                "metadata": copy.deepcopy(forfeit_error.parse_error.parse_result.metadata),
                "candidates": forfeit_error.parse_error.parse_result.metadata.get("candidates", []),
            }

            # Compute per-player API costs up to point of forfeit
            metadata.update(self.console._compute_cost_metadata(ordered_players, cost_baseline))

            # Create MatchResult with forfeit metadata and winner
            match_result = MatchResult(
                winner=forfeit_error.winner,  # Opponent wins
                final_state=copy.deepcopy(forfeit_state),
                events=list(runtime.events),
                seed=runtime.seed,
                metadata=metadata,
            )

            # Emit MATCH_END event with forfeit result
            self._dispatch_event(
                EventType.MATCH_END,
                events=runtime.events,
                result=match_result,
            )
            match_result.events = list(runtime.events)

            # Clear context
            self.event_bus.clear_context("match_id", "phase_index")

            # Return artifact with forfeited match result
            return MatchArtifact(
                match_index=self.match_index,
                result=match_result,
                events=list(runtime.events),
                replay_events=list(self.replay_events),
            )

        # Clear context
        self.event_bus.clear_context("match_id", "phase_index")

        # Return artifact with both sanitized snapshots and replay-ready events
        return MatchArtifact(
            match_index=self.match_index,
            result=match_result,
            events=list(runtime.events),  # Sanitized for recording
            replay_events=list(self.replay_events),  # Original objects for spectator replay
        )

    def _create_match_runtime(self) -> MatchExecutionContext:
        """Create match runtime (isolated, does not touch Console state)."""
        # Use canonical match ID format: match_{hex8}
        match_id = f"match_{uuid.uuid4().hex[:8]}"

        if self.seed is not None:
            rng = RandomGenerator(self.seed)
        else:
            rng = RandomGenerator(_entropy_seed())

        return MatchExecutionContext(
            match_id=match_id,
            seed=rng.seed,
            rng=rng,
            started_at=time.time(),
        )

    def _create_infrastructure_runtime(self, exec_ctx: MatchExecutionContext) -> MatchRuntime:
        """
        Create MatchRuntime infrastructure context bound to this worker.

        Mirrors Console._create_infrastructure_runtime but routes through the worker's
        isolated event bus so gameplay events remain sandboxed until replay.
        """
        infrastructure = MatchRuntime(
            console=self,
            game=self.game,
            match_id=exec_ctx.match_id,
            session_id=self.console.session_state.session_id,
            batch_id=self.batch_ctx.batch_id,
            seed=exec_ctx.seed or 0,
            max_turns=self.console.max_turns,
            recorder=self.console.recorder,
            logger=self.logger,
            rng=exec_ctx.rng,
            previous_match_result=self.previous_match_result,
            events_list=exec_ctx.events,  # TL6: for replay parity
        )
        exec_ctx.infrastructure = infrastructure
        return infrastructure

    def _prepare_players(self, players: List[Player]) -> None:
        """Prepare players (isolated, mirrors Console._prepare_players fully)."""
        for player in players:
            # Reset conversation history
            if hasattr(player, "reset_conversation"):
                player.reset_conversation()

            # Bind fresh ConversationManager with isolated event bus
            conversation = ConversationManager(player_name=player.name, event_bus=self.event_bus)
            if hasattr(player, "bind_conversation_manager"):
                player.bind_conversation_manager(conversation)

            # Inject logger (use parent console's logger)
            if hasattr(player, "logger"):
                player.logger = self.console.logger
            if hasattr(player, "bind_provider_call_journal"):
                player.bind_provider_call_journal(self.console.provider_call_journal)

    def _run_handshake(
        self,
        players: List[Player],
        runtime: MatchExecutionContext,
        infra_runtime: MatchRuntime,
        game_state: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Run handshake phase (isolated implementation)."""
        state = copy.deepcopy(game_state)
        player_names = [p.name for p in players]
        for player in players:
            from .interaction import phase_protocol

            context = HandshakeContext(
                match_id=runtime.match_id,
                player_name=player.name,
                opponent_names=[name for name in player_names if name != player.name],
                game_name=self.game.__class__.__name__,
                seed=runtime.seed,
                handshake_template_id="default",
                metadata={
                    "interaction_protocol": phase_protocol(
                        self.game, player, "handshake", self.console._config
                    ),
                    "game_instructions": getattr(self.game, "instructions", ""),
                    "allowed_actions": getattr(self.game, "allowed_actions", []),
                    "default_handshake_template": getattr(
                        self.game, "default_handshake_template", None
                    ),
                },
            )
            if (context.metadata or {}).get("interaction_protocol") == "contract-v1":
                from .interaction import require_native_lifecycle

                require_native_lifecycle(player, "handshake")
            bundle = player.build_handshake_bundle(context)
            from .interaction import check_handshake_bundle

            interaction = check_handshake_bundle(bundle, context)
            prompt_blocks = [
                {
                    "key": block.key,
                    "content": block.content,
                    "metadata": block.metadata if block.metadata else {},
                }
                for block in bundle.blocks
            ]
            controller_format = (
                (bundle.metadata.get("composition") or {}).get("inputs") or {}
            ).get("handshake_controller_format")

            self._dispatch_event(
                EventType.PLAYER_HANDSHAKE_START,
                events=runtime.events,
                player=player.name,
                match_id=runtime.match_id,
                prompt_text=bundle.text,
                prompt_composition=copy.deepcopy(bundle.metadata.get("composition")),
                prompt_blocks=prompt_blocks,
                controller_format=controller_format,
            )

            try:
                response = player.execute_handshake(bundle, context)
            except PlayerResponseUnavailableError as unavailable:
                self._dispatch_event(
                    EventType.PLAYER_HANDSHAKE_ABORT,
                    events=runtime.events,
                    player=player.name,
                    accepted=False,
                    normalized_response=None,
                    response_text=None,
                    controller_metadata={
                        "response_available": False,
                        "failure_kind": "provider_response_unavailable",
                    },
                    controller_format=controller_format,
                    prompt_text=bundle.text,
                    prompt_composition=copy.deepcopy(bundle.metadata.get("composition")),
                    prompt_blocks=prompt_blocks,
                    renderer_output=None,
                    usage_info=None,
                    provider_call=unavailable.provider_call,
                    retries=unavailable.retries,
                    retry_durations=unavailable.retry_durations,
                    attempt_durations=unavailable.attempt_durations,
                    reason=str(unavailable),
                )
                raise HandshakeUnavailableError(
                    error=unavailable,
                    abort_state=state,
                ) from unavailable
            response_text = response.response_text
            usage_info = response.usage_info

            result = (
                interaction.contract.validate_handshake(response_text, context)
                if interaction
                else player.controller.validate_handshake(response_text, context=context)
            )
            controller_metadata = result.metadata or {}
            normalized_response = result.normalized_response
            if normalized_response is None and result.accepted:
                normalized_response = result.raw_response or response_text

            if not result.accepted:
                self._dispatch_event(
                    EventType.PLAYER_HANDSHAKE_ABORT,
                    events=runtime.events,
                    player=player.name,
                    accepted=False,
                    normalized_response=normalized_response,
                    response_text=response_text,
                    controller_metadata=controller_metadata,
                    controller_format=controller_format,
                    prompt_text=bundle.text,
                    prompt_composition=copy.deepcopy(bundle.metadata.get("composition")),
                    prompt_blocks=prompt_blocks,
                    renderer_output=None,
                    usage_info=usage_info,
                    provider_call=response.provider_call,
                    retries=response.retries,
                    retry_durations=response.retry_durations,
                    attempt_durations=response.attempt_durations,
                    reason=result.reason,
                )
                raise HandshakeRejectedError(
                    player_name=player.name,
                    reason=result.reason,
                    abort_state=state,
                )

            try:
                updated_state = self.game.on_handshake_complete(state, player.name, result)
                if updated_state is not None:
                    state = updated_state
                infra_runtime.initial_state = state
            finally:
                self._dispatch_event(
                    EventType.PLAYER_HANDSHAKE_COMPLETE,
                    events=runtime.events,
                    player=player.name,
                    accepted=True,
                    normalized_response=normalized_response or "",
                    response_text=response_text,
                    controller_metadata=controller_metadata,
                    controller_format=controller_format,
                    prompt_text=bundle.text,
                    prompt_composition=copy.deepcopy(bundle.metadata.get("composition")),
                    prompt_blocks=prompt_blocks,
                    renderer_output=None,
                    usage_info=usage_info,
                    provider_call=response.provider_call,
                    retries=response.retries,
                    retry_durations=response.retry_durations,
                    attempt_durations=response.attempt_durations,
                )

        runtime.handshake_completed = True
        return state

    def get_player_action(
        self,
        player_view: Dict[str, Any],
        player: Player,
        game: Game,
        *,
        turn_context: TurnContext,
        extras: Optional[Dict[str, Any]] = None,
        interaction=None,
    ) -> ActionResult:
        """
        Worker-scoped version of Console.get_player_action().

        TurnLoop obtains this via runtime._console to keep legacy behaviour while the
        worker isolates side effects from the parent console/event bus.
        """
        from .types import ActionParseError, MatchAbortedError, ParseFailurePolicy

        if interaction is None:
            from .interaction import resolve_turn_interaction

            config = self.console._config
            interaction = resolve_turn_interaction(game, player, player_view, turn_context, config)
        decision_kwargs = {"interaction": interaction} if interaction is not None else {}
        try:
            action_result = player.decide(
                copy.deepcopy(player_view) if turn_context.decision_id else player_view,
                turn_context=turn_context,
                extras=extras,
                **decision_kwargs,
            )
        except ActionParseError as parse_error:
            # Handle parse failure via game policy (PF1-PF3)
            policy = self._handle_parse_failure(player, parse_error, turn_context)

            if policy == ParseFailurePolicy.ABORT_MATCH:
                # PF4: Raise MatchAbortedError (caller emits MATCH_END before propagating)
                raise MatchAbortedError(
                    player_name=player.name,
                    parse_error=parse_error,
                    turn_context=turn_context,
                    policy=policy,
                )
            elif policy == ParseFailurePolicy.SKIP_TURN:
                # Return sentinel ActionResult preserving original ParseResult metadata
                # Must include parser_success=False to maintain contract
                sentinel_metadata = (
                    dict(parse_error.parse_result.metadata)
                    if parse_error.parse_result.metadata
                    else {}
                )
                sentinel_metadata.update(
                    {
                        "parser_success": False,  # Truthful parse status
                        "_skip_turn": True,
                        "parse_error": parse_error.parse_result.error,
                        "policy": "skip_turn",
                        "raw_prompt": parse_error.parse_result.prompt_text,
                        "prompt_blocks": parse_error.parse_result.prompt_blocks,
                        "renderer_output": parse_error.parse_result.renderer_output,
                        "controller_format": parse_error.parse_result.controller_format,
                        "prompt_composition": copy.deepcopy(
                            parse_error.parse_result.prompt_composition
                        ),
                        "controller_metadata": parse_error.parse_result.metadata,
                        "usage_info": parse_error.parse_result.usage_info,
                        "provider_call": parse_error.parse_result.provider_call,
                        "retries": parse_error.parse_result.retries,
                        "retry_durations": parse_error.parse_result.retry_durations,
                        "attempt_durations": parse_error.parse_result.attempt_durations,
                    }
                )
                return ActionResult(
                    action="__SKIP_TURN__",
                    raw_response=parse_error.parse_result.raw_response,
                    reasoning=parse_error.parse_result.reasoning,
                    metadata=sentinel_metadata,
                )
            elif policy == ParseFailurePolicy.FORFEIT:
                if getattr(game, "teams", ()):
                    raise ValueError(
                        "FORFEIT cannot declare an individual winner in a team Match; "
                        "choose ABORT_MATCH, SKIP_TURN or RETRY_ONCE"
                    )
                # Failing player forfeits - opponent wins
                # For 2-player games, winner is the other player
                # For multiplayer (>2), use first opponent (game-specific logic may vary)
                from .types import MatchForfeitedError

                # Get all player names from worker's player list
                all_players = [p.name for p in self.players]
                if turn_context.decision_id and len(all_players) != 2:
                    raise ValueError(
                        "Simultaneous FORFEIT requires exactly two Players in the match; "
                        f"received {len(all_players)}"
                    )
                opponents = [name for name in all_players if name != player.name]
                winner = opponents[0] if opponents else None

                if not winner:
                    raise RuntimeError(
                        f"FORFEIT policy requires at least 2 players, found only {player.name}"
                    )

                raise MatchForfeitedError(
                    player_name=player.name,
                    parse_error=parse_error,
                    turn_context=turn_context,
                    policy=policy,
                    winner=winner,
                )
            elif policy == ParseFailurePolicy.RETRY_ONCE:
                # Track retry budget: only retry once per player per turn
                # Use turn context to check if we've already retried
                retry_key = f"{turn_context.match_id}_{turn_context.turn_number}_{player.name}"

                # Check if we have a retry budget tracker (create if needed)
                if retry_key in self._retry_budget:
                    # Already retried once - fall back to ABORT_MATCH
                    raise MatchAbortedError(
                        player_name=player.name,
                        parse_error=parse_error,
                        turn_context=turn_context,
                        policy=ParseFailurePolicy.ABORT_MATCH,
                    )

                # Mark this turn as retried
                self._retry_budget[retry_key] = True

                # Retry: call player.decide() again with same inputs
                try:
                    action_result = player.decide(
                        copy.deepcopy(player_view) if turn_context.decision_id else player_view,
                        turn_context=turn_context,
                        extras=extras,
                        **decision_kwargs,
                    )
                    # Retry succeeded - clear retry budget and return result
                    del self._retry_budget[retry_key]
                except ActionParseError as retry_error:
                    # Retry failed - clear budget and fall back to ABORT_MATCH
                    del self._retry_budget[retry_key]

                    # PF1/PF2 compliance: Emit parse failure event for retry failure
                    # Even though we're forcing ABORT_MATCH, we must record the second parse failure
                    self._handle_parse_failure(
                        player,
                        retry_error,
                        turn_context,
                        forced_policy=ParseFailurePolicy.ABORT_MATCH,
                    )

                    raise MatchAbortedError(
                        player_name=player.name,
                        parse_error=retry_error,
                        turn_context=turn_context,
                        policy=ParseFailurePolicy.ABORT_MATCH,
                    )
            else:
                raise RuntimeError(f"Unknown ParseFailurePolicy: {policy}")
        except Exception:
            # SPEC-CONSOLE S5: provider/gameplay failures retain their actionable
            # type and message; lifecycle cleanup adds context without replacing them.
            raise

        from .interaction import check_action_result

        check_action_result(action_result, interaction)
        if not isinstance(action_result, ActionResult):
            raise TypeError(
                f"Player {player.name}.decide() must return ActionResult, "
                f"got {type(action_result).__name__}"
            )
        if not action_result.action or not str(action_result.action).strip():
            raise ValueError(
                f"Player {player.name}.decide() returned empty action. "
                f"Action must be non-empty string."
            )
        return action_result

    def _handle_parse_failure(
        self,
        player: Player,
        error: "ActionParseError",
        turn_context: TurnContext,
        game: Optional[Game] = None,
        *,
        forced_policy: Optional["ParseFailurePolicy"] = None,
    ) -> "ParseFailurePolicy":
        """
        Handle parse failures on the worker event bus to preserve replay fidelity.

        ``MatchRuntime`` supplies the exact Game context as part of its stable
        helper contract. Workers already own an isolated Game clone; accepting
        the explicit value keeps the adapter signature aligned while retaining
        that isolated instance as the defensive default.
        """
        from .types import ActionParseError

        if not isinstance(error, ActionParseError):  # Defensive - should never happen
            raise TypeError(f"Expected ActionParseError, got {type(error).__name__}")

        parse_result = error.parse_result
        effective_game = game if game is not None else self.game
        from .types import ParseFailurePolicy

        policy = (
            ParseFailurePolicy.ABORT_MATCH
            if parse_result.metadata.get("contract_integrity_error")
            else forced_policy
            or effective_game.on_action_parse_failure(player.name, error, turn_context)
        )

        self._dispatch_event(
            EventType.PLAYER_ACTION_PARSE_FAILED,
            events=self._active_runtime_events,
            player=player.name,
            match_id=turn_context.match_id,
            turn_number=turn_context.turn_number,
            parse_result={
                "success": parse_result.success,
                "error": parse_result.error,
                "raw_response": parse_result.raw_response,
                "reasoning": parse_result.reasoning,
                "metadata": parse_result.metadata,
                "candidates": parse_result.metadata.get("candidates", []),
            },
            raw_response=parse_result.raw_response,
            policy_outcome=policy.value,
            prompt_text=parse_result.prompt_text,
            prompt_composition=copy.deepcopy(parse_result.prompt_composition),
            prompt_blocks=parse_result.prompt_blocks,
            response_text=parse_result.raw_response,
            renderer_output=parse_result.renderer_output,
            controller_format=parse_result.controller_format,
            controller_metadata=parse_result.metadata,
            usage_info=parse_result.usage_info,
            provider_call=parse_result.provider_call,
            retries=parse_result.retries,
            retry_durations=parse_result.retry_durations,
            attempt_durations=parse_result.attempt_durations,
            **(
                {"decision_id": turn_context.decision_id, "phase_index": turn_context.phase_index}
                if turn_context.decision_id is not None
                else {}
            ),
        )

        if self.logger:
            self.logger.warning(
                f"Parse failure for {player.name} at turn {turn_context.turn_number}. "
                f"Error: {parse_result.error}. Policy: {policy.value}"
            )

        return policy

    def emit_turn(
        self,
        state_before: Dict[str, Any],
        state_after: Dict[str, Any],
        player: str,
        action: ActionResult,
        *,
        turn_context: Any,
        events: Optional[List[Event]] = None,
    ) -> None:
        """Worker-scoped gameplay emission that mirrors Console.emit_turn()."""
        if isinstance(turn_context, dict):
            ctx_dict = dict(turn_context)
            phase_index = ctx_dict.get("phase_index", 0)
            match_id = ctx_dict.get("match_id", state_before.get("match_id"))
            event_turn_context = type(
                "TurnContextAdapter",
                (),
                {"phase_index": phase_index, "to_dict": lambda self: dict(ctx_dict)},
            )()
        else:
            ctx_dict = turn_context.to_dict()
            phase_index = turn_context.phase_index
            match_id = turn_context.match_id
            event_turn_context = turn_context

        # Update event bus context for phase_index (E3)
        self.event_bus.update_context(phase_index=phase_index)

        from .event_factory import EventFactory

        payload = (
            EventFactory(str(match_id))
            .turn(
                player=player,
                action=action,
                state_before=state_before,
                state_after=state_after,
                turn_context=event_turn_context,
            )
            .data
        )

        self._dispatch_event(EventType.GAMEPLAY, events=events, **payload)

        # Clear phase_index from context after emission
        self.event_bus.clear_context("phase_index")

    def _safe_status(self, state: Any) -> GameStatus:
        """Get game status (isolated)."""
        return self.game.status(state)

    def _run_conclusion(
        self, players: List[Player], result: MatchResult, runtime: MatchExecutionContext
    ) -> None:
        """Run conclusion phase (isolated implementation)."""
        match_ctx = PlayerMatchContext(
            match_id=runtime.match_id,
            players=[player.name for player in players],
            game_name=result.metadata.get("game", ""),
            seed=runtime.seed,
            handshake_completed=runtime.handshake_completed,
            rng_info={"seed": runtime.seed},
        )
        concluding_player = None
        conclusion_reflection: Optional[str] = None

        policy = self.console._config.conclusion
        concluding_players = _resolve_concluding_players(policy, players, result.winner)
        if not concluding_players:
            return

        if self.game.status(result.final_state).is_over:
            concluding_player = self.game.requires_conclusion(result.final_state)

        concluding_names = {p.name for p in concluding_players}
        if concluding_player and concluding_player not in concluding_names:
            logger = getattr(self.console, "logger", None)
            if logger:
                logger.debug(
                    f"Ignoring requires_conclusion='{concluding_player}' not in policy set"
                )
            concluding_player = None

        outcome_text = _format_match_outcome(result.winner, result.metadata)

        if concluding_player:
            target = next((p for p in concluding_players if p.name == concluding_player), None)
            if target is None:
                raise ValueError(
                    f"{self.game.__class__.__name__}.requires_conclusion returned unknown player '{concluding_player}'"
                )

            prompt = self.game.get_conclusion_prompt(concluding_player, result.final_state)
            match_ctx.conclusion_prompt = prompt
            conclusion_reflection = target.conclude(result, match_context=match_ctx)
            parsed = self.game.parse_conclusion(concluding_player, conclusion_reflection)
            result.final_state = self.game.on_conclusion_received(
                result.final_state, concluding_player, parsed
            )

        for player in concluding_players:
            if player.name == concluding_player:
                reflection = conclusion_reflection
            else:
                match_ctx.conclusion_prompt = None
                reflection = player.conclude(result, match_context=match_ctx)

            prompt_payload = player._get_last_exchange("conclusion") or {}
            _require_conclusion_prompt_payload(player, prompt_payload)
            reflection_text = reflection or ""
            controller_metadata = prompt_payload.get("controller_metadata") or {}
            prompt_text = prompt_payload.get("prompt_text") or ""
            self._dispatch_event(
                EventType.PLAYER_CONCLUSION,
                events=runtime.events,
                player=player.name,
                reflection_text=reflection_text,
                outcome=outcome_text,
                prompt_text=prompt_text,
                prompt_blocks=prompt_payload.get("prompt_blocks", []),
                response_text=prompt_payload.get("response_text", reflection_text),
                renderer_output=prompt_payload.get("renderer_output", {}),
                controller_format=prompt_payload.get("controller_format", ""),
                controller_metadata=controller_metadata,
                usage_info=prompt_payload.get("usage_info"),
                provider_call=prompt_payload.get("provider_call"),
                prompt_composition=copy.deepcopy(prompt_payload.get("prompt_composition")),
            )

    def _dispatch_event(
        self, event_type: EventType, events: Optional[List[Event]], **payload
    ) -> None:
        """
        Dispatch event to isolated event bus and capture snapshot.

        Mirrors Console._dispatch_event behavior:
        1. Emit to spectators via event_bus.emit()
        2. Capture Event snapshot for runtime.events list
        """
        # Redact known credentials only in observation copies, never in live
        # Player/Game objects or the actual response-source input.
        secrets = tuple(
            secret
            for player in self.players
            for secret in getattr(player, "_credential_values", ())
        )
        payload = redact(payload, secrets)

        # Selectively deepcopy payload, excluding objects that may contain unpicklable elements
        event_payload: Dict[str, Any] = {}
        for key, value in payload.items():
            # Don't deepcopy Player, Game, or Spectator objects
            if isinstance(value, (Player, Game, Spectator)):
                event_payload[key] = value
            # Don't deepcopy lists of Player/Game/Spectator objects
            elif (
                isinstance(value, list)
                and value
                and isinstance(value[0], (Player, Game, Spectator))
            ):
                event_payload[key] = value
            else:
                event_payload[key] = copy.deepcopy(value)

        # Capture the exact envelope before any callback can interrupt delivery.
        emitted_event = self.event_bus._make_event(event_type, **event_payload)
        if events is not None:
            events.append(self._make_event_snapshot(emitted_event))
        event_context = dict(emitted_event.context or {})
        self.replay_events.append((event_type, event_payload, event_context))
        self.event_bus._emit_event(emitted_event)

        if event_type == EventType.GAMEPLAY:
            turn_context = event_payload.get("turn_context") or {}
            action = event_payload.get("action") or {}
            self.console._emit_console_event(
                EventType.CONSOLE_WORKER_TURN,
                {
                    "worker_id": self.match_index,
                    "match_index": self.match_index,
                    "match_id": str(event_payload.get("match_id") or ""),
                    "seed": self.seed,
                    "turn_number": int(turn_context.get("turn_number") or 0),
                    "phase_index": int(event_payload.get("phase_index") or 0),
                    "player": str(event_payload.get("player") or ""),
                    "action": str(action.get("value") or ""),
                    "state_before": copy.deepcopy(event_payload.get("state_before") or {}),
                    "state_after": copy.deepcopy(event_payload.get("state_after") or {}),
                },
            )

    def _make_event_snapshot(self, emitted_event: Event) -> Event:
        """Snapshot the emitted facts without generating a second clock."""
        context = copy.deepcopy(emitted_event.context)
        payload = emitted_event.data

        # Selectively deepcopy payload for snapshot, converting player/game objects to names
        snapshot_data: Dict[str, Any] = {}
        for key, value in payload.items():
            if isinstance(value, (Player, Game, Spectator)):
                snapshot_data[key] = getattr(value, "name", value.__class__.__name__)
            elif (
                isinstance(value, list)
                and value
                and isinstance(value[0], (Player, Game, Spectator))
            ):
                snapshot_data[key] = [
                    getattr(item, "name", item.__class__.__name__) for item in value
                ]
            else:
                snapshot_data[key] = copy.deepcopy(value)

        return Event(
            type=emitted_event.type,
            data=snapshot_data,
            context=context,
            timestamp=emitted_event.timestamp,
            duration=emitted_event.duration,
        )


class Console:
    """Execution engine coordinating session/batch/match lifecycles."""

    def __init__(
        self,
        *,
        config: Optional[AgentDeckConfig] = None,
        session: Optional[SessionContext] = None,
        seed: Optional[int] = None,
        recorder: Optional[Recorder] = None,
        spectators: Optional[List[Spectator]] = None,
        logger: Optional[AgentDeckLogger] = None,
        runtime_monitors: Optional[List[Monitor]] = None,
        provider_call_journal: Optional[ProviderCallJournal] = None,
        session_factory: Optional[
            Callable[[AgentDeckConfig, SessionContext, int], SessionState]
        ] = None,
    ) -> None:
        """
        Construct a new console instance.

        Args:
            config: Session configuration (defaults to AgentDeckConfig()).
            session: Legacy SessionContext. When provided it will be adapted to SessionState.
            seed: Optional seed override (takes precedence over config/session seeds).
            recorder: Recorder instance to capture match dialogue (optional).
            spectators: Spectators that observe every batch/match (optional).
            logger: Structured logger instance (optional).
            runtime_monitors: Additive execution-host observers that do not
                alter authored session policy or prepared identity.
            provider_call_journal: Provider-attempt custody matching the declared
                session policy.
            session_factory: Custom factory producing SessionState from config.
        """
        validate_seed(seed)
        if session is None:
            session = SessionContext.create(config or AgentDeckConfig())
        base_config = session._policy._snapshot()
        session.ensure_directories()

        self._session_seed_source = (
            "console_seed"
            if seed is not None
            else "session_seed" if base_config.seed is not None else "generated_session_seed"
        )
        self._prepared_configuration: Optional[Dict[str, Any]] = None
        self._session_context = session
        resolved_seed = seed
        if resolved_seed is None:
            resolved_seed = base_config.seed if base_config.seed is not None else _entropy_seed()
        base_config.seed = resolved_seed
        # One effective policy drives execution and evidence. Public configuration
        # handles are inspection copies, including on a caller-owned reservation.
        self._config = base_config
        session._resolved_config = base_config

        factory = session_factory or self._default_session_factory
        self.session_state = factory(base_config._snapshot(), session, resolved_seed)

        self.logger = logger
        self.recorder = recorder
        self.max_turns = base_config.max_turns
        if provider_call_journal is None:
            provider_call_journal = create_provider_call_journal(
                base_config.provider_call_custody,
                directory=session.provider_call_directory,
            )
        validate_provider_call_journal(
            provider_call_journal,
            required_mode=base_config.provider_call_custody,
        )
        self.provider_call_journal = provider_call_journal

        # Match EventBus (buffered, replayed in order)
        self.event_bus = EventBus(session_id=self.session_state.session_id)

        # Console EventBus (live, immediate) - SPEC-MONITOR v1.0.0 §6.1 ML1
        # Inject session logger for proper exception context (§6.3 EI4 / §8.1)
        self.console_bus = EventBus(session_id=self.session_state.session_id, logger=self.logger)

        # SPEC-CONSOLE §5: Auto-attach MatchReporter when spectators=None
        if spectators is None:
            from agentdeck.spectators import MatchReporter

            self._base_spectators: List[Spectator] = [MatchReporter()]
        else:
            self._base_spectators = spectators
        self._temp_spectators: List[Spectator] = []
        self._session_started = False
        self._session_closed = False
        self._total_matches = 0
        self._current_batch_id: Optional[str] = None
        self._current_match_id: Optional[str] = None
        self._current_phase_index: Optional[int] = None
        # Optional mechanic-owned selection metadata. Custom mechanics may not
        # publish a first actor; in that case metadata resolution falls back to
        # the prepared ordered-player identity (SPEC-CONSOLE M5).
        self.first_player_info: Optional[Dict[str, Any]] = None
        self._match_counter: int = 0
        self._current_match_index: Optional[int] = None
        self._current_match_seed: Optional[int] = None
        self._rng = RandomGenerator(self.session_state.seed)
        self.game: Optional[Game] = None
        self.players: List[Player] = []
        self._execution_snapshot: Optional[_ExecutionSnapshot] = None
        self._retry_budget: Dict[str, bool] = {}

        # Subscribe recorder and base spectators to match EventBus
        if self.recorder is not None:
            self.event_bus.subscribe(self.recorder)
            self.recorder.bind_session(session)

        # LI1 & LI4: Inject logger into session spectators before subscription
        for spectator in self._base_spectators:
            if getattr(spectator, "logger", None) is None:
                spectator.logger = self.logger
            self.event_bus.subscribe(spectator)

        # Setup monitors for console EventBus - SPEC-MONITOR v1.0.0 §6.1 ML2-ML5
        self._setup_monitors(base_config)
        self._setup_runtime_monitors(runtime_monitors or [])

        # Emit SESSION_START immediately
        self._emit_session_start()

    @property
    def total_matches(self) -> int:
        """Number of finalized Matches, including outcomes in a failed batch."""
        return self._total_matches

    @property
    def spectators(self) -> List[Spectator]:
        """Return the session-scoped spectator set (copy)."""
        return list(self._base_spectators)

    # ------------------------------------------------------------------ #
    # Public API                                                         #
    # ------------------------------------------------------------------ #

    def run_checkpointed(
        self,
        game: Game,
        players: List[Player],
        *,
        checkpoint,
        resume: bool = False,
        seed: Optional[int] = None,
    ) -> MatchResult:
        """Execute or resume one supported Match with durable safe boundaries."""
        from .checkpoint import CheckpointError, _CheckpointSession

        if self._session_closed:
            raise RuntimeError("Console session already closed")
        if getattr(self, "_checkpoint_session", None) is not None or self._current_batch_id:
            raise CheckpointError("Console already has an active execution")
        validate_seed(seed)
        with _CheckpointSession(
            self, game, players, checkpoint=checkpoint, resume=resume, seed=seed
        ) as checkpoint_session:
            self._checkpoint_session = checkpoint_session
            try:
                results = self.run(
                    game,
                    players,
                    matches=1,
                    seed=checkpoint_session.seed,
                    batch_id=checkpoint_session.batch_id,
                    # Resume retains the original MATCH_START and its seed provenance.
                    _seed_source="play_seed" if seed is not None else self._session_seed_source,
                )
                assert self.recorder is not None  # Checked by _CheckpointSession composition.
                health = self.recorder.delivery_health(results, checkpoint_session.batch_id)
                if health.get("status") != "complete":
                    # Finalization may already have consumed provider responses. Keep
                    # the terminal guard instead of advertising a successful checkpoint.
                    raise CheckpointError("Checkpoint recording delivery is incomplete")
                result = results[0]
                result.metadata["recording_health"] = health
                checkpoint_session.complete(result)
                return result
            finally:
                self._checkpoint_session = None

    @property
    def config(self) -> AgentDeckConfig:
        """Inspect the effective Session policy without changing live execution."""
        return self._config._snapshot()

    def run(
        self,
        game: Game,
        players: List[Player],
        *,
        matches: int = 1,
        seed: Optional[int] = None,
        spectators: Optional[List[Spectator]] = None,
        batch_id: Optional[str] = None,
        _seed_source: Optional[str] = None,
    ) -> List[MatchResult]:
        """Execute a batch of matches and return MatchResult instances."""
        if self._session_closed:
            raise RuntimeError("Console session already closed")
        validate_batch_numbers(matches, seed)
        if batch_id is not None and not batch_id.strip():
            raise ValueError("batch_id cannot be empty")

        self._validate_execution_components(game, players)

        diagnostics = roster_diagnostics(self._config, [p.name for p in players])
        if diagnostics:
            raise ConfigurationError(diagnostics)
        batch_id = batch_id or self._next_batch_id()
        base_seed = seed if seed is not None else self.session_state.seed
        batch_ctx = BatchContext(
            batch_id=batch_id,
            seed=base_seed,
            started_at=time.time(),
            seed_source=_seed_source
            or ("play_seed" if seed is not None else self._session_seed_source),
        )

        # This operational write must not be swallowed as a spectator exception.
        self._session_context._record_batch(batch_id)

        # LI1 & LI4: Attach temporary spectators for this run and inject logger
        temp_spectators = spectators or []
        previous_temp_count = len(self._temp_spectators)
        try:
            for spectator in temp_spectators:
                if getattr(spectator, "logger", None) is None:
                    spectator.logger = self.logger
                self.event_bus.subscribe(spectator)
                self._temp_spectators.append(spectator)
        except (Exception, KeyboardInterrupt):
            for spectator in self._temp_spectators[previous_temp_count:]:
                self.event_bus.unsubscribe(spectator)
            del self._temp_spectators[previous_temp_count:]
            raise

        self._current_batch_id = batch_id
        self.event_bus.update_context(batch_id=batch_id)
        self._dispatch_event(
            EventType.BATCH_START,
            events=None,
            batch_id=batch_id,
            game=game,  # Pass game object (Recorder expects this)
            players=players,  # Pass player objects (Recorder expects this, not names)
            matches=matches,  # Use 'matches' keyword per Recorder signature
            fairness_policy=self._build_fairness_policy_metadata(),
            **self._preparation_identity(),
        )

        # Track all match seeds for BATCH_END (T3/R3)
        seeds_used = []

        try:
            # Route based on concurrency setting (SPEC-PARALLEL v1.0.0 §6-8)
            # concurrency == 1: Use legacy direct path (byte-for-byte compatible)
            # concurrency > 1: Use parallel path UNLESS game uses previous_match_result

            if self._config.concurrency == 1:
                for player in players:
                    player.controller.bind_game(game)
                # Legacy path: Direct play_match calls (no deep-copy isolation)
                batch_start_time = time.time()
                match_durations = []

                # Emit CONSOLE_BATCH_START - SPEC-MONITOR v1.0.0 §6.2 EM3
                self._emit_console_event(
                    EventType.CONSOLE_BATCH_START,
                    {
                        "batch_id": batch_ctx.batch_id,
                        "total_matches": matches,
                        "concurrency": 1,
                        "mode": "sequential",
                        "base_seed": base_seed,
                    },
                )

                for index in range(matches):
                    match_seed = self._derive_match_seed(base_seed, index)

                    # Determine previous match result for stateful ordering (batch-local scope)
                    previous_match_result = (
                        batch_ctx.match_results[-1] if batch_ctx.match_results else None
                    )

                    result = self.play_match(
                        game,
                        players,
                        batch_ctx,
                        match_index=index,
                        seed=match_seed,
                        previous_match_result=previous_match_result,
                    )
                    batch_ctx.match_results.append(result)
                    # Capture actual runtime seed (may differ from match_seed when entropy-derived)
                    seeds_used.append(result.seed)

                    # Track metrics
                    duration = result.metadata.get("duration", 0)
                    match_durations.append(duration)

                    # Emit CONSOLE_BATCH_PROGRESS - SPEC-MONITOR v1.0.0 §6.2 EM6
                    completed = index + 1
                    elapsed = time.time() - batch_start_time
                    avg_duration = (
                        sum(match_durations) / len(match_durations) if match_durations else 0
                    )
                    remaining = matches - completed
                    eta = avg_duration * remaining if avg_duration > 0 and remaining > 0 else None

                    self._emit_console_event(
                        EventType.CONSOLE_BATCH_PROGRESS,
                        {
                            "batch_id": batch_ctx.batch_id,
                            "completed": completed,
                            "total": matches,
                            "in_progress": 0,
                            "failed": 0,
                            "elapsed_time": elapsed,
                            "estimated_remaining": eta,
                        },
                    )

                    if (
                        result.metadata.get("outcome") == "unavailable"
                        and self._config.unavailable_match_policy == "stop_batch"
                    ):
                        raise BatchStoppedError(
                            outcome="unavailable",
                            match_id=next(
                                str(event.context["match_id"])
                                for event in reversed(result.events)
                                if event.context.get("match_id")
                            ),
                            completed_matches=completed,
                            planned_matches=matches,
                        )

                # Emit CONSOLE_BATCH_COMPLETE - SPEC-MONITOR v1.0.0 §6.2 EM4
                total_duration = time.time() - batch_start_time
                avg_match_duration = (
                    sum(match_durations) / len(match_durations) if match_durations else 0
                )

                self._emit_console_event(
                    EventType.CONSOLE_BATCH_COMPLETE,
                    {
                        "batch_id": batch_ctx.batch_id,
                        "completed": len(seeds_used),
                        "total": matches,
                        "failed": 0,
                        "duration": total_duration,
                        "avg_match_duration": avg_match_duration,
                        "seeds_used": seeds_used,
                    },
                )
            else:
                # Check if game OVERRIDES get_player_order (not just inherits default)
                # Base Game class defines get_player_order() returning None, so we check
                # if the game's class actually implements it (not inherited from base)
                game_overrides_player_order = (
                    type(game).get_player_order is not Game.get_player_order
                )

                if game_overrides_player_order:
                    # PO1: Fallback to sequential with warning (not debug)
                    if self.logger:
                        self.logger.warning(
                            f"Falling back to sequential execution (concurrency=1): "
                            f"game.get_player_order() may use previous_match_result "
                            f"(not supported in parallel mode). Requested concurrency={self._config.concurrency}."
                        )
                    _, seeds_used = self._run_sequential(
                        game=game,
                        players=players,
                        batch_ctx=batch_ctx,
                        base_seed=base_seed,
                        matches=matches,
                    )
                else:
                    # Parallel execution: matches run concurrently
                    _, seeds_used = self._run_parallel(
                        game=game,
                        players=players,
                        batch_ctx=batch_ctx,
                        base_seed=base_seed,
                        matches=matches,
                    )
        except (Exception, KeyboardInterrupt) as exc:
            # Ensure seeds_used reflects any completed matches before failure
            seeds_used = [result.seed for result in batch_ctx.match_results]
            # BATCH_END with T3-required metadata even on failure
            self._dispatch_event(
                EventType.BATCH_END,
                events=None,
                batch_id=batch_id,
                results=list(batch_ctx.match_results),
                matches_completed=len(batch_ctx.match_results),  # T3
                duration=time.time() - batch_ctx.started_at,  # T3
                seeds_used=seeds_used,  # T3: seed list for deterministic reconstruction
                error=str(exc),
            )
            raise
        else:
            # BATCH_END with complete T3 metadata
            self._dispatch_event(
                EventType.BATCH_END,
                events=None,
                batch_id=batch_id,
                results=list(batch_ctx.match_results),
                matches_completed=len(batch_ctx.match_results),  # T3
                duration=time.time() - batch_ctx.started_at,  # T3
                seeds_used=seeds_used,  # T3: seed list for deterministic reconstruction
            )
        finally:
            self._prepared_configuration = None
            self.event_bus.clear_context("batch_id")
            self._current_batch_id = None
            for spectator in self._temp_spectators:
                self.event_bus.unsubscribe(spectator)
            self._temp_spectators.clear()

        return list(batch_ctx.match_results)

    def _preparation_identity(self) -> dict:
        if self._prepared_configuration is None:
            return {}
        return {key: self._prepared_configuration[key] for key in ("plan_sha256", "run_name")}

    def _run_sequential(
        self,
        game: Game,
        players: List[Player],
        batch_ctx: BatchContext,
        base_seed: Optional[int],
        matches: int,
    ) -> tuple[List[MatchResult], List[Optional[int]]]:
        """
        Execute matches sequentially using _MatchWorker (SPEC-PARALLEL v1.0.0 §7).

        Uses workers even in sequential mode to ensure consistent isolation semantics
        with parallel execution. Events are replayed in order to preserve spectator
        experience.

        Args:
            game: Game instance (will be cloned per worker)
            players: Player instances (will be cloned per worker)
            batch_ctx: Batch context metadata
            base_seed: Base seed for deterministic seeding
            matches: Number of matches to execute

        Returns:
            Tuple of (match_results, seeds_used)
        """
        batch_start_time = time.time()
        match_durations = []

        # Emit CONSOLE_BATCH_START - SPEC-MONITOR v1.0.0 §6.2 EM3
        self._emit_console_event(
            EventType.CONSOLE_BATCH_START,
            {
                "batch_id": batch_ctx.batch_id,
                "total_matches": matches,
                "concurrency": 1,
                "mode": "sequential",
                "base_seed": base_seed,
            },
        )

        seeds_used = []

        for index in range(matches):
            match_seed = self._derive_match_seed(base_seed, index)
            effective_seed = match_seed
            if effective_seed is None:
                self._match_counter += 1
                effective_seed = self._rng.fork(f"match-{self._match_counter}").seed

            # Determine previous match result for stateful ordering
            previous_match_result = batch_ctx.match_results[-1] if batch_ctx.match_results else None

            # Create worker with cloned game/players
            worker = _MatchWorker(
                game=game,
                players=players,
                console=self,
                match_index=index,
                seed=effective_seed,
                batch_ctx=batch_ctx,
                previous_match_result=previous_match_result,
            )

            # Execute match and preserve any partial facts before propagating failure.
            try:
                artifact = worker.run()
            except (Exception, KeyboardInterrupt):
                if worker.error_artifact is not None:
                    self._replay_events(worker.error_artifact.replay_events)
                self._sync_player_metrics(players, worker.players, worker.metric_baselines)
                raise

            # Replay events to main event bus (preserves spectator ordering)
            try:
                self._replay_events(artifact.replay_events)
            finally:
                self._sync_player_metrics(players, worker.players, worker.metric_baselines)

            # A terminal policy error is persisted but is not a completed slot.
            if worker.batch_terminal_error is not None:
                raise worker.batch_terminal_error

            # Store result
            batch_ctx.match_results.append(artifact.result)
            seeds_used.append(artifact.result.seed)

            # Track metrics
            duration = artifact.result.metadata.get("duration", 0)
            match_durations.append(duration)

            # Emit CONSOLE_BATCH_PROGRESS - SPEC-MONITOR v1.0.0 §6.2 EM6
            # (Even in sequential mode, allows monitors to track progress if attached)
            completed = index + 1
            elapsed = time.time() - batch_start_time
            avg_duration = sum(match_durations) / len(match_durations) if match_durations else 0
            remaining = matches - completed
            eta = avg_duration * remaining if avg_duration > 0 and remaining > 0 else None

            self._emit_console_event(
                EventType.CONSOLE_BATCH_PROGRESS,
                {
                    "batch_id": batch_ctx.batch_id,
                    "completed": completed,
                    "total": matches,
                    "in_progress": 0,  # Sequential has no concurrent workers
                    "failed": 0,  # Sequential aborts on first failure
                    "elapsed_time": elapsed,
                    "estimated_remaining": eta,
                },
            )

        # Emit CONSOLE_BATCH_COMPLETE - SPEC-MONITOR v1.0.0 §6.2 EM4
        total_duration = time.time() - batch_start_time
        avg_match_duration = sum(match_durations) / len(match_durations) if match_durations else 0

        self._emit_console_event(
            EventType.CONSOLE_BATCH_COMPLETE,
            {
                "batch_id": batch_ctx.batch_id,
                "completed": len(seeds_used),
                "total": matches,
                "failed": 0,
                "duration": total_duration,
                "avg_match_duration": avg_match_duration,
                "seeds_used": seeds_used,
            },
        )

        return list(batch_ctx.match_results), seeds_used

    def _run_parallel(
        self,
        game: Game,
        players: List[Player],
        batch_ctx: BatchContext,
        base_seed: Optional[int],
        matches: int,
    ) -> tuple[List[MatchResult], List[Optional[int]]]:
        """
        Execute matches in parallel using ThreadPoolExecutor (SPEC-PARALLEL v1.0.0 §7).

        Workers execute concurrently with deep-copy isolation. Events are replayed
        in match_index order to preserve spectator/recorder experience.

        Args:
            game: Game instance (will be cloned per worker)
            players: Player instances (will be cloned per worker)
            batch_ctx: Batch context metadata
            base_seed: Base seed for deterministic seeding
            matches: Number of matches to execute

        Returns:
            Tuple of (match_results, seeds_used)

        Note: Uses ThreadPoolExecutor (not ProcessPoolExecutor) because:
              - LLM I/O is network-bound, releases GIL
              - Deep-copy is simpler than pickle/unpickle
              - Shared Console reference for helpers works naturally
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        concurrency = self._config.concurrency
        batch_start_time = time.time()

        # Emit CONSOLE_BATCH_START - SPEC-MONITOR v1.0.0 §6.2 EM3
        self._emit_console_event(
            EventType.CONSOLE_BATCH_START,
            {
                "batch_id": batch_ctx.batch_id,
                "total_matches": matches,
                "concurrency": concurrency,
                "mode": "parallel",
                "base_seed": base_seed,
            },
        )

        # Pre-create all workers with deterministic seeds
        workers = []
        for index in range(matches):
            match_seed = self._derive_match_seed(base_seed, index)
            effective_seed = match_seed
            if effective_seed is None:
                self._match_counter += 1
                effective_seed = self._rng.fork(f"match-{self._match_counter}").seed

            # Note: previous_match_result is None for all matches in parallel execution
            # (per SPEC-PARALLEL §8 limitation)
            worker = _MatchWorker(
                game=game,
                players=players,
                console=self,
                match_index=index,
                seed=effective_seed,
                batch_ctx=batch_ctx,
                previous_match_result=None,
                emit_worker_events=True,  # Emit CONSOLE_WORKER_START/COMPLETE (SPEC-MONITOR §6.2 EM5)
            )
            workers.append(worker)

        # Execute workers in parallel
        artifacts: List[Optional[tuple[MatchArtifact, _MatchWorker]]] = [None] * matches
        completed_count = 0
        failed_count = 0
        match_durations = []
        failure_exc: Optional[BaseException] = None

        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            # Submit all workers
            future_to_worker = {executor.submit(worker.run): worker for worker in workers}

            try:
                # Collect results as they complete
                for future in as_completed(future_to_worker):
                    worker = future_to_worker[future]

                    if future.cancelled():
                        continue
                    try:
                        artifact = future.result()
                        artifacts[artifact.match_index] = (artifact, worker)
                        if worker.batch_terminal_error is not None:
                            raise worker.batch_terminal_error

                        # Track metrics
                        duration = artifact.result.metadata.get("duration", 0)
                        match_durations.append(duration)
                        completed_count += 1

                        # Emit CONSOLE_WORKER_COMPLETE - SPEC-MONITOR v1.0.0 §6.2 EM5
                        self._emit_console_event(
                            EventType.CONSOLE_WORKER_COMPLETE,
                            {
                                "worker_id": worker.match_index,
                                "match_index": worker.match_index,
                                "duration": duration,
                                "winner": artifact.result.winner,
                                "turns": artifact.result.metadata.get("turns", 0),
                                "completed_at": time.time(),
                                **{
                                    key: copy.deepcopy(artifact.result.metadata[key])
                                    for key in (
                                        "outcome",
                                        "team_outcomes",
                                        "decision_count",
                                        "resolved_phase_count",
                                    )
                                    if key in artifact.result.metadata
                                },
                            },
                        )

                        # Calculate actual in_progress: min(concurrency, remaining matches)
                        remaining = matches - completed_count - failed_count
                        in_progress = min(concurrency, remaining)

                        # Emit CONSOLE_BATCH_PROGRESS - SPEC-MONITOR v1.0.0 §6.2 EM6
                        elapsed = time.time() - batch_start_time
                        avg_duration = (
                            sum(match_durations) / len(match_durations) if match_durations else 0
                        )
                        eta = (
                            avg_duration * remaining if avg_duration > 0 and remaining > 0 else None
                        )

                        self._emit_console_event(
                            EventType.CONSOLE_BATCH_PROGRESS,
                            {
                                "batch_id": batch_ctx.batch_id,
                                "completed": completed_count,
                                "total": matches,
                                "in_progress": in_progress,
                                "failed": failed_count,
                                "elapsed_time": elapsed,
                                "estimated_remaining": eta,
                            },
                        )

                    except (Exception, KeyboardInterrupt) as exc:
                        # Worker failed
                        failed_count += 1
                        if failure_exc is None:
                            failure_exc = exc
                        if worker.error_artifact is not None:
                            artifacts[worker.match_index] = (worker.error_artifact, worker)

                        # Emit CONSOLE_WORKER_FAILED - SPEC-MONITOR v1.0.0 §6.2 EM5
                        self._emit_console_event(
                            EventType.CONSOLE_WORKER_FAILED,
                            {
                                "worker_id": worker.match_index,
                                "match_index": worker.match_index,
                                "error_type": type(exc).__name__,
                                "error_message": str(exc),
                                "failed_at": time.time(),
                            },
                        )

                        # Best-effort cancellation of remaining work (SPEC-PARALLEL FP1)
                        for pending_future in future_to_worker:
                            if pending_future is future:
                                continue
                            pending_future.cancel()
                        # Do not stop collecting: running workers may already have
                        # paid responses or terminal facts that must become Records.
            except KeyboardInterrupt as exc:
                failure_exc = failure_exc or exc
                for pending_future in future_to_worker:
                    pending_future.cancel()

        # Executor shutdown has drained started workers. If collection itself was
        # interrupted, recover each observed artifact before propagating; no new
        # execution or guessed outcome is introduced here.
        for future, worker in future_to_worker.items():
            if future.cancelled() or artifacts[worker.match_index] is not None:
                continue
            try:
                artifact = future.result()
                artifacts[worker.match_index] = (artifact, worker)
            except (Exception, KeyboardInterrupt) as exc:
                failure_exc = failure_exc or exc
                if worker.error_artifact is not None:
                    artifacts[worker.match_index] = (worker.error_artifact, worker)

        # Replay events in match_index order (preserves spectator observation semantics)
        seeds_used: List[Optional[int]] = []
        try:
            with self.event_bus.defer_interrupts():
                for item in artifacts:
                    if item is None:
                        continue
                    artifact, worker = item

                    self._replay_events(artifact.replay_events)
                    if (
                        artifact.result.metadata.get("outcome") != "execution_error"
                        and worker.batch_terminal_error is None
                    ):
                        batch_ctx.match_results.append(artifact.result)
                        seeds_used.append(artifact.result.seed)

                    # Sync clone metrics back to original players
                    self._sync_player_metrics(players, worker.players, worker.metric_baselines)
        except KeyboardInterrupt as interrupted:
            failure_exc = failure_exc or interrupted

        if failure_exc is not None:
            raise failure_exc

        # Emit CONSOLE_BATCH_COMPLETE - SPEC-MONITOR v1.0.0 §6.2 EM4
        total_duration = time.time() - batch_start_time
        avg_match_duration = sum(match_durations) / len(match_durations) if match_durations else 0

        self._emit_console_event(
            EventType.CONSOLE_BATCH_COMPLETE,
            {
                "batch_id": batch_ctx.batch_id,
                "completed": completed_count,
                "total": matches,
                "failed": failed_count,
                "duration": total_duration,
                "avg_match_duration": avg_match_duration,
                "seeds_used": seeds_used,
            },
        )

        return list(batch_ctx.match_results), seeds_used

    def _replay_events(
        self, replay_events: List[tuple[EventType, Dict[str, Any], Dict[str, Any]]]
    ) -> None:
        """
        Replay captured events to main EventBus (SPEC-PARALLEL v1.0.0 §6-7).

        Events captured from worker are replayed in order to main EventBus,
        preserving spectator observation semantics. Events contain original
        Player/Game objects (not sanitized), so spectators receive the same
        payload structure as in sequential execution.

        CRITICAL: Temporarily restores worker's event bus context (match_id,
        phase_index, etc.) before each emission to ensure spectators see
        correct context metadata.

        Args:
            replay_events: List of (event_type, payload, context) tuples from worker
        """
        # Save current main bus context
        saved_context = dict(self.event_bus._base_context)

        with self.event_bus.defer_interrupts():
            try:
                for event_type, payload, context in replay_events:
                    # Temporarily restore worker's context (match_id, phase_index, etc.)
                    self.event_bus._base_context.clear()
                    # Preserve worker emission timestamps for faithful observability artifacts.
                    self.event_bus._base_context.update(dict(context))

                    # Emit with original payload (spectators get Player/Game objects, not names)
                    self.event_bus.emit(event_type, **payload)
                    if event_type in (EventType.MATCH_END, EventType.MATCH_END.value):
                        self._total_matches += 1

            finally:
                # Always restore main bus context
                self.event_bus._base_context.clear()
                self.event_bus._base_context.update(saved_context)

    @staticmethod
    def _validate_execution_components(game: Game, players: List[Player]) -> None:
        """Fail before response acquisition when the Record cannot describe a run."""
        required = ("run", "setup", "status", "get_view", "update", "get_player_order")
        missing = [name for name in required if not callable(getattr(game, name, None))]
        if missing:
            raise NotImplementedError(f"Game execution interface is missing: {', '.join(missing)}")
        components: List[tuple[str, object]] = [("Game", game)]
        for player in players:
            components.extend(
                [
                    (f"Player {player.name!r}", player),
                    (f"Controller for {player.name!r}", player.controller),
                    (f"Renderer for {player.name!r}", player.renderer),
                ]
            )
        for label, component in components:
            try:
                describe = getattr(component, "describe", None)
                description = (
                    describe()
                    if callable(describe)
                    else {"name": type(component).__name__, "module": type(component).__module__}
                )
                if not isinstance(description, dict):
                    raise TypeError("describe() must return a dict")
                json.dumps(description, allow_nan=False)
            except Exception as exc:
                raise ValueError(f"{label} descriptor is not JSON-serializable: {exc}") from exc
        policy = getattr(game.on_action_parse_failure, "__func__", game.on_action_parse_failure)
        if len(players) == 1 and policy is Game.on_action_parse_failure and not game.teams:
            raise ValueError(
                "A single-player Game must override on_action_parse_failure; "
                "the inherited FORFEIT policy requires an opponent. "
                "Choose an explicit policy such as ParseFailurePolicy.ABORT_MATCH."
            )

    def _execution_error_result(
        self, snapshot: _ExecutionSnapshot, error: BaseException
    ) -> Optional[MatchResult]:
        """Finalize only a started, unfinished Match using observed state and usage."""
        runtime = snapshot.runtime
        event_types = {event.type for event in runtime.events}
        if (
            EventType.MATCH_START.value not in event_types
            or EventType.MATCH_END.value in event_types
        ):
            return None
        gameplay = [event for event in runtime.events if event.type == EventType.GAMEPLAY.value]
        committed = getattr(error, "committed_state", None)
        if snapshot.terminal_state is not None:
            state = snapshot.terminal_state
        elif getattr(runtime.infrastructure, "mechanic", None) == "simultaneous":
            # Collection snapshots are not transitions. Prefer the mechanic's
            # full committed snapshot, including private Game state.
            if not isinstance(committed, dict):
                committed = getattr(runtime.infrastructure, "_last_committed_state", None)
            state = (
                committed
                if isinstance(committed, dict)
                else next(
                    (
                        event.data["state_after"]
                        for event in reversed(runtime.events)
                        if event.type == "phase_resolved"
                    ),
                    snapshot.initial_state,
                )
            )
        else:
            state = gameplay[-1].data["state_after"] if gameplay else snapshot.initial_state
        cost_metadata = self._compute_cost_metadata(snapshot.players, snapshot.cost_baseline)
        metadata = self._build_match_metadata(
            snapshot.game,
            [player.name for player in snapshot.players],
            snapshot.player_order,
            snapshot.order_source,
            snapshot.first_player,
            time.time() - runtime.started_at,
            runtime,
            False,
            len(gameplay),
            cost_metadata["player_costs"],
            cost_metadata["cost"],
            snapshot.batch,
        )
        metadata.update(cost_metadata)
        metadata.update(
            outcome="execution_error",
            error_type=type(error).__name__,
            error_message=str(error),
            state_observation="last_observed",
        )
        if isinstance(error, ProviderResponseProjectionError):
            metadata["failed_provider_response"] = {
                "provider_call": copy.deepcopy(error.provider_call),
                "usage_info": copy.deepcopy(error.usage_info),
            }
        failure_context = getattr(error, "match_context", None)
        if isinstance(failure_context, dict):
            # Preserve mechanic attribution, not arbitrary exception attributes.
            metadata["error_context"] = {
                key: failure_context[key]
                for key in ("match_id", "phase_index", "turn_number", "player_name")
                if key in failure_context
            }
        if snapshot.terminal_state is not None:
            metadata["terminal_game_state_observed"] = True
            if snapshot.terminal_team_outcomes:
                metadata["team_outcomes"] = dict(snapshot.terminal_team_outcomes)
        if isinstance(error, (PlayerResponseUnavailableError, KeyboardInterrupt)):
            metadata["cost"] = None
        return MatchResult(
            winner=snapshot.terminal_winner if snapshot.terminal_state is not None else None,
            final_state=copy.deepcopy(state),
            events=list(runtime.events),
            seed=runtime.seed,
            metadata=metadata,
        )

    def _sync_player_metrics(
        self, originals: List[Player], clones: List[Player], baselines: Dict[str, Dict[str, Any]]
    ) -> None:
        """Propagate aggregate metrics (e.g., total_cost) from clones back to originals."""
        original_map = {player.name: player for player in originals}

        for clone in clones:
            original = original_map.get(clone.name)
            if original is None:
                continue

            baseline = baselines[clone.name]
            if hasattr(clone, "total_cost") and hasattr(original, "total_cost"):
                after = _player_cost_snapshot(clone)
                current = _player_cost_snapshot(original)
                known_delta = after["known_total_cost"] - baseline["known_total_cost"]
                if hasattr(original, "known_total_cost"):
                    original.known_total_cost = current["known_total_cost"] + known_delta
                original.total_cost = (
                    None
                    if current["total_cost"] is None or after["total_cost"] is None
                    else current["total_cost"] + known_delta
                )
                if after["unknown_cost_calls"] is not None:
                    setattr(
                        original,
                        "_unknown_cost_calls",
                        (current["unknown_cost_calls"] or 0)
                        + after["unknown_cost_calls"]
                        - (baseline["unknown_cost_calls"] or 0),
                    )

            if hasattr(clone, "total_tokens") and hasattr(original, "total_tokens"):
                original.total_tokens += clone.total_tokens - baseline["total_tokens"]

            if hasattr(clone, "response_times") and hasattr(original, "response_times"):
                start = baselines[clone.name]["response_times"]
                original.response_times.extend(copy.deepcopy(clone.response_times[start:]))

    def _determine_player_order_and_baseline(
        self,
        game: Game,
        players: List[Player],
        runtime: MatchExecutionContext,
        previous_match_result: Optional[MatchResult],
        *,
        match_index: int,
    ) -> tuple[List[Player], List[int], str, Dict[str, Any], Dict[str, Dict[str, Any]]]:
        """
        Determine player order and capture cost baseline.

        Extracted from play_match() to enable reuse in worker path.

        Returns:
            Tuple of (ordered_players, player_order, player_order_source, first_player, cost_baseline)
        """
        # Call game hook with match context (allows state-dependent ordering)
        match_context_for_hook = PlayerMatchContext(
            match_id=runtime.match_id,
            players=[p.name for p in players],
            game_name=game.__class__.__name__,
            seed=runtime.seed,
            handshake_completed=False,  # Not started yet
            rng_info={"seed": runtime.seed},
            previous_match_result=previous_match_result,  # Batch-local (M4)
        )

        # Check if game has get_player_order hook
        if hasattr(game, "get_player_order"):
            game_ordered = game.get_player_order(
                players, rng=runtime.rng, match_context=match_context_for_hook
            )
        else:
            game_ordered = None

        # Determine ordered players and source
        original_players = list(players)  # Keep original for metadata
        if game_ordered is not None:
            if not self._is_default_fairness_policy():
                raise ordering_conflict(self._config)
            # Game overrode ordering - validate (H4)
            self._validate_player_list(players, game_ordered)
            ordered_players = game_ordered
            player_order_source = "game"
        else:
            ordered_players = self._apply_console_fairness_policy(
                players, runtime.rng, match_index=match_index
            )
            player_order_source = "console"

        # Calculate player_order indices and first_player metadata
        player_order = [original_players.index(p) for p in ordered_players]
        first_player = {
            "name": ordered_players[0].name,
            "index": player_order[0],
            "ordered_index": 0,
        }

        # Track per-player API cost baseline prior to handshake/turns
        cost_baseline = {
            player.name: _player_cost_snapshot(player)
            for player in ordered_players
            if hasattr(player, "total_cost")
        }

        # Log at DEBUG level (M4)
        if self.logger:
            self.logger.debug(
                f"Player order determined: {[p.name for p in ordered_players]} (source: {player_order_source})"
            )

        return ordered_players, player_order, player_order_source, first_player, cost_baseline

    def _compute_cost_metadata(
        self,
        ordered_players: List[Player],
        cost_baseline: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Calculate Match-local known subtotals and uncertainty from cumulative deltas."""
        player_costs: Dict[str, Optional[float]] = {}
        player_known_costs: Dict[str, float] = {}
        for player in ordered_players:
            if player.name not in cost_baseline:
                continue
            before = cost_baseline[player.name]
            after = _player_cost_snapshot(player)
            known_delta = max(0.0, after["known_total_cost"] - before["known_total_cost"])
            if before["unknown_cost_calls"] is not None and after["unknown_cost_calls"] is not None:
                unknown = after["unknown_cost_calls"] > before["unknown_cost_calls"]
            else:
                # Older custom Players lack a counter; an unavailable cumulative
                # total cannot establish a known Match-local cost.
                unknown = after["total_cost"] is None
            player_known_costs[player.name] = known_delta
            player_costs[player.name] = None if unknown else known_delta
        known_cost = sum(player_known_costs.values(), 0.0)
        return {
            "player_costs": player_costs,
            "player_known_costs": player_known_costs,
            "known_cost_usd": known_cost,
            "cost": None if any(cost is None for cost in player_costs.values()) else known_cost,
        }

    def _execution_configuration(self) -> Dict[str, Any]:
        """Preserve the resolved settings in the execution event, including replay input."""
        config = self._config
        policy = config.conclusion
        return {
            "max_turns": config.max_turns,
            "concurrency": config.concurrency,
            "conclusion": {"enabled": policy.enabled, "mode": policy.mode, "player": policy.player},
            "assurance": "resolved_session_configuration",
            "origin": "not_tracked",
        }

    def _build_match_metadata(
        self,
        game: Game,
        player_names: List[str],
        player_order: List[int],
        player_order_source: str,
        first_player: Dict[str, Any],
        match_duration: float,
        runtime: MatchExecutionContext,
        truncated: bool,
        turn_count: int,
        player_costs: Dict[str, Optional[float]],
        total_match_cost: Optional[float],
        batch_ctx: BatchContext,
    ) -> Dict[str, Any]:
        """
        Build match metadata dictionary.

        Extracted from play_match() to enable reuse in worker path.

        Returns:
            Match metadata dict
        """
        started_iso = datetime.fromtimestamp(runtime.started_at, tz=timezone.utc).isoformat()
        ended_iso = datetime.fromtimestamp(
            runtime.started_at + match_duration, tz=timezone.utc
        ).isoformat()

        metadata = {
            "game": game.__class__.__name__,
            "players": player_names,  # Recorder expects this (ordered list post-ordering)
            "player_names": player_names,  # Ordered list post-ordering
            "player_summaries": copy.deepcopy(runtime.player_summaries),
            "player_order": player_order,  # Original indices (M4)
            "player_order_source": player_order_source,  # "console" or "game" (M4)
            "first_player": first_player,  # {"name": str, "index": int} (M4)
            "fairness_policy": self._build_fairness_policy_metadata(
                player_order=player_order,
                first_player=first_player,
            ),
            "duration": match_duration,
            "duration_seconds": match_duration,
            "started_at": started_iso,
            "ended_at": ended_iso,
            "handshake_completed": runtime.handshake_completed,
            "seed": runtime.seed,
            "batch_id": batch_ctx.batch_id,
            "truncated_by_max_turns": truncated,
            **_recorded_execution_counts(runtime.events),  # M1: recorded decisions / distinct turns
            "player_costs": player_costs,
            "cost": total_match_cost,
            "schema_version": Recorder.SCHEMA_VERSION,
            **(
                {"checkpoint": self._checkpoint_session.provenance()}
                if getattr(self, "_checkpoint_session", None) is not None
                else {}
            ),
        }
        if getattr(runtime.infrastructure, "mechanic", None) == "simultaneous":
            metadata.update(
                mechanic="simultaneous",
                outcome="truncated" if truncated else "completed",
                resolved_phase_count=sum(e.type == "phase_resolved" for e in runtime.events),
                first_player=None,
            )
            # Administrative order is retained in player_order. It is not an
            # effective first decision advantage in a joint phase.
            metadata["fairness_policy"]["effective_first_player"] = None
        if getattr(game, "teams", ()):
            # A terminal classification is added separately from Game.status().
            # The empty map declares scope even before a terminal result exists;
            # consumers must not guess scope from arbitrary historical Game state.
            metadata["team_outcomes"] = {}
            metadata.setdefault("outcome", "completed")
        if truncated:
            metadata["outcome"] = "truncated"
        return metadata

    def _build_handshake_rejected_result(
        self,
        *,
        game: Game,
        ordered_players: List[Player],
        player_names: List[str],
        player_order: List[int],
        player_order_source: str,
        first_player: Dict[str, Any],
        cost_baseline: Dict[str, Dict[str, Any]],
        runtime: MatchExecutionContext,
        batch_ctx: BatchContext,
        rejection: HandshakeRejectedError,
    ) -> MatchResult:
        """Create the canonical incomplete Match for a rejected handshake."""
        match_duration = time.time() - runtime.started_at
        metadata = self._build_match_metadata(
            game,
            player_names,
            player_order,
            player_order_source,
            first_player,
            match_duration,
            runtime,
            False,
            0,
            {},
            0.0,
            batch_ctx,
        )
        metadata.update(self._compute_cost_metadata(ordered_players, cost_baseline))
        metadata.update(
            {
                "outcome": "aborted",
                "abort_reason": "handshake_rejected",
                "failing_player": rejection.player_name,
                "handshake_rejection_reason": rejection.reason,
                "handshake_completed": False,
                "turns": 0,
            }
        )
        return MatchResult(
            winner=None,
            final_state=copy.deepcopy(rejection.abort_state),
            events=list(runtime.events),
            seed=runtime.seed,
            metadata=metadata,
        )

    def _build_handshake_unavailable_result(
        self,
        *,
        game: Game,
        ordered_players: List[Player],
        player_names: List[str],
        player_order: List[int],
        player_order_source: str,
        first_player: Dict[str, Any],
        cost_baseline: Dict[str, Dict[str, Any]],
        runtime: MatchExecutionContext,
        batch_ctx: BatchContext,
        unavailability: HandshakeUnavailableError,
    ) -> MatchResult:
        """Create the canonical incomplete Match for exhausted provider attempts."""
        match_duration = time.time() - runtime.started_at
        metadata = self._build_match_metadata(
            game,
            player_names,
            player_order,
            player_order_source,
            first_player,
            match_duration,
            runtime,
            False,
            0,
            {},
            0.0,
            batch_ctx,
        )
        metadata.update(self._compute_cost_metadata(ordered_players, cost_baseline))
        provider_call = unavailability.error.provider_call
        dispatch_started = any(
            isinstance(attempt, dict) and attempt.get("sdk_request") is not None
            for attempt in provider_call.get("attempts", [])
        )
        metadata.update(
            {
                "outcome": "unavailable",
                "abort_reason": "provider_response_unavailable",
                "failing_player": unavailability.error.player_name,
                "handshake_completed": False,
                "turns": 0,
                "provider_call_id": unavailability.error.call_id,
                "provider": unavailability.error.provider,
                "provider_model": unavailability.error.model,
                "provider_error_type": unavailability.error.cause_type,
                "provider_error": unavailability.error.cause_message,
                "response_available": False,
                "cost_status": (
                    "unavailable" if dispatch_started or metadata["cost"] is None else "known"
                ),
                "cost": None if dispatch_started else metadata["cost"],
            }
        )
        return MatchResult(
            winner=None,
            final_state=copy.deepcopy(unavailability.abort_state),
            events=list(runtime.events),
            seed=runtime.seed,
            metadata=metadata,
        )

    def _resolve_first_player_metadata(
        self,
        fallback_first_player: Dict[str, Any],
        ordered_players: List[Player],
        player_order: List[int],
        selected_first_player: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Resolve first-player metadata to the actor that actually played first.

        Turn-based mechanics may choose first actor at runtime (after MATCH_START).
        When available, selected_first_player index is interpreted against ordered_players
        and mapped back to original index via player_order.
        """
        selected = (
            selected_first_player if selected_first_player is not None else self.first_player_info
        )
        if not selected:
            return dict(fallback_first_player)

        selected_name = selected.get("name")
        selected_index = selected.get("index")
        ordered_index: Optional[int] = None

        if isinstance(selected_index, int) and 0 <= selected_index < len(ordered_players):
            ordered_index = selected_index
        elif selected_name:
            for idx, player in enumerate(ordered_players):
                if player.name == selected_name:
                    ordered_index = idx
                    break

        if ordered_index is None:
            return dict(fallback_first_player)

        original_index = (
            player_order[ordered_index]
            if isinstance(player_order, list) and 0 <= ordered_index < len(player_order)
            else ordered_index
        )
        return {
            "name": ordered_players[ordered_index].name,
            "index": original_index,
            "ordered_index": ordered_index,
        }

    def play_match(
        self,
        game: Game,
        players: List[Player],
        batch_ctx: BatchContext,
        *,
        match_index: int,
        seed: Optional[int],
        previous_match_result: Optional[MatchResult] = None,
    ) -> MatchResult:
        """Execute one match and finalize any observed failure before raising."""
        self._execution_snapshot = None
        try:
            return self._play_match(
                game,
                players,
                batch_ctx,
                match_index=match_index,
                seed=seed,
                previous_match_result=previous_match_result,
            )
        except (Exception, KeyboardInterrupt) as exc:
            snapshot = self._execution_snapshot
            if snapshot is not None:
                result = self._execution_error_result(snapshot, exc)
                if result is not None:
                    self._dispatch_event(
                        EventType.MATCH_END, events=snapshot.runtime.events, result=result
                    )
            raise
        finally:
            self.event_bus.clear_context("match_id", "phase_index")
            self._current_match_id = None
            self._current_match_index = None
            self._current_match_seed = None
            self._current_phase_index = None
            self._execution_snapshot = None
            self.game = None
            self.players = []

    def _play_match(
        self,
        game: Game,
        players: List[Player],
        batch_ctx: BatchContext,
        *,
        match_index: int,
        seed: Optional[int],
        previous_match_result: Optional[MatchResult] = None,
    ) -> MatchResult:
        """Execute a single match."""
        checkpoint_session = getattr(self, "_checkpoint_session", None)
        restoring = checkpoint_session is not None and checkpoint_session.resume
        if restoring:
            assert checkpoint_session is not None
            runtime, ordering = checkpoint_session.runtime_and_order()
            ordered_players, player_order, player_order_source, first_player, cost_baseline = (
                ordering
            )
        else:
            runtime = self._create_match_runtime(seed)
            ordered_players, player_order, player_order_source, first_player, cost_baseline = (
                self._determine_player_order_and_baseline(
                    game,
                    players,
                    runtime,
                    previous_match_result,
                    match_index=match_index,
                )
            )
        self.first_player_info = None

        player_names = [player.name for player in ordered_players]
        self._execution_snapshot = _ExecutionSnapshot(
            game,
            ordered_players,
            runtime,
            batch_ctx,
            player_order,
            player_order_source,
            first_player,
            cost_baseline,
        )

        self.game = game
        self.players = list(ordered_players)
        self._current_match_id = runtime.match_id
        self._current_match_index = match_index
        self._current_match_seed = runtime.seed
        self.event_bus.update_context(match_id=runtime.match_id, phase_index=None)

        self._prepare_players(ordered_players)

        infra_runtime = self._create_infrastructure_runtime(game, runtime, previous_match_result)

        if restoring:
            assert checkpoint_session is not None
            checkpoint_session.restore(runtime, infra_runtime, ordered_players)
        else:
            setup_events = []
            match_opened = False

            def dispatch_game_event(event_type, **payload):
                if match_opened:
                    infra_runtime.emit_event(event_type, **payload)
                else:
                    setup_events.append((event_type, copy.deepcopy(payload)))

            temp_emitter = GameEventEmitter(
                self.event_bus, runtime.match_id, dispatch=dispatch_game_event
            )
            temp_factory = EventFactory(runtime.match_id)
            game.bind_event_factory(temp_factory)
            game.bind_event_emitter(temp_emitter)
            try:
                setup_rng = infra_runtime.fork_rng("setup")
                assert setup_rng.seed is not None
                state = game.setup(player_names, seed=setup_rng.seed)
                if not isinstance(state, dict):
                    raise TypeError(
                        f"{game.__class__.__name__}.setup() must return a dict, got {type(state).__name__}"
                    )
                state.setdefault("_turn_count", 1)
                state["_first_player_idx"] = 0
                self._execution_snapshot.initial_state = copy.deepcopy(state)
                infra_runtime.validate_state(state)

                runtime.player_summaries = _capture_player_summaries(ordered_players)
                self._dispatch_event(
                    EventType.MATCH_START,
                    events=runtime.events,
                    game=game,  # Recorder expects game object
                    execution_config=self._execution_configuration(),
                    players=ordered_players,  # Recorder expects player objects (ordered)
                    player_summaries=runtime.player_summaries,
                    match_id=runtime.match_id,
                    seed=runtime.seed,  # Per SPEC-OBSERVABILITY §9.1
                    player_names=player_names,  # Ordered list post-ordering
                    player_order=player_order,  # Original indices
                    player_order_source=player_order_source,  # "console" or "game"
                    first_player=first_player,  # {"name": str, "index": int}
                    fairness_policy=self._build_fairness_policy_metadata(
                        match_index=match_index,
                        player_order=player_order,
                        first_player=first_player,
                    ),
                    execution_configuration=execution_configuration(
                        game=game,
                        players=ordered_players,
                        config=self._config,
                        seed=runtime.seed,
                        seed_source=batch_ctx.seed_source,
                        base_seed=batch_ctx.seed,
                        match_index=match_index,
                        player_order=player_order,
                        player_order_source=player_order_source,
                        preparation=self._prepared_configuration,
                        producer=self._session_context._producer,
                    ),
                    **self._preparation_identity(),
                )

                match_opened = True
                for setup_event_type, setup_payload in setup_events:
                    infra_runtime.emit_event(setup_event_type, **setup_payload)
                setup_events.clear()

                try:
                    state = self._run_handshake(
                        game, ordered_players, runtime, infra_runtime, state
                    )
                except HandshakeRejectedError as rejection:
                    match_result = self._build_handshake_rejected_result(
                        game=game,
                        ordered_players=ordered_players,
                        player_names=player_names,
                        player_order=player_order,
                        player_order_source=player_order_source,
                        first_player=first_player,
                        cost_baseline=cost_baseline,
                        runtime=runtime,
                        batch_ctx=batch_ctx,
                        rejection=rejection,
                    )
                    self._dispatch_event(
                        EventType.MATCH_END,
                        events=runtime.events,
                        result=match_result,
                    )
                    match_result.events = list(runtime.events)
                    self.event_bus.clear_context("match_id", "phase_index")
                    self._current_match_id = None
                    self._current_match_index = None
                    self._current_match_seed = None
                    self._current_phase_index = None
                    self.game = None
                    self.players = []
                    return match_result
                except HandshakeUnavailableError as unavailability:
                    match_result = self._build_handshake_unavailable_result(
                        game=game,
                        ordered_players=ordered_players,
                        player_names=player_names,
                        player_order=player_order,
                        player_order_source=player_order_source,
                        first_player=first_player,
                        cost_baseline=cost_baseline,
                        runtime=runtime,
                        batch_ctx=batch_ctx,
                        unavailability=unavailability,
                    )
                    self._dispatch_event(
                        EventType.MATCH_END,
                        events=runtime.events,
                        result=match_result,
                    )
                    match_result.events = list(runtime.events)
                    self.event_bus.clear_context("match_id", "phase_index")
                    self._current_match_id = None
                    self._current_match_index = None
                    self._current_match_seed = None
                    self._current_phase_index = None
                    self.game = None
                    self.players = []
                    return match_result

                self._execution_snapshot.initial_state = copy.deepcopy(state)
                infra_runtime.initial_state = state
                infra_runtime.validate_state(state)
            finally:
                game.bind_event_factory(None)
                game.bind_event_emitter(None)
                temp_emitter.clear_phase_index()

            if checkpoint_session is not None:
                infra_runtime.checkpoint(infra_runtime.initial_state)

        from .types import MatchAbortedError, MatchForfeitedError

        try:
            # Call game.run(runtime, players) - mechanic-agnostic delegation (SPEC-GAME v0.6.0)
            from .mechanics.turn_based import TurnResult

            result = game.run(infra_runtime, ordered_players)

            # Extract result (TurnResult or compatible tuple)
            if isinstance(result, TurnResult):
                final_state = result.final_state
                truncated = result.truncated_by_max_turns
            else:
                # Backward compat: game returned tuple (final_state, events, truncated)
                final_state, _, truncated = result

            # Count turns from final state
            turn_count = final_state.get("_turn_count", 0)
            runtime.truncated_by_max_turns = truncated
        except MatchAbortedError as abort_error:
            match_duration = time.time() - runtime.started_at

            abort_state = copy.deepcopy(getattr(abort_error, "abort_state", {}))
            abort_turn = abort_error.turn_context.turn_number if abort_error.turn_context else 0
            resolved_first_player = self._resolve_first_player_metadata(
                first_player,
                ordered_players,
                player_order,
            )

            metadata = self._build_match_metadata(
                game,
                player_names,
                player_order,
                player_order_source,
                resolved_first_player,
                match_duration,
                runtime,
                False,
                abort_turn,
                {},
                0.0,
                batch_ctx,
            )

            metadata["outcome"] = "aborted"
            metadata["abort_reason"] = "parse_failure"
            metadata["failing_player"] = abort_error.player_name
            metadata["policy"] = abort_error.policy.value
            metadata["abort_turn"] = abort_turn

            if abort_error.turn_context is not None:
                metadata["abort_turn_context"] = {
                    "match_id": abort_error.turn_context.match_id,
                    "turn_number": abort_error.turn_context.turn_number,
                    "phase_index": abort_error.turn_context.phase_index,
                    "player": abort_error.turn_context.player,
                    "started_at": abort_error.turn_context.started_at,
                    "duration": abort_error.turn_context.duration,
                    "rng_seed": abort_error.turn_context.rng_seed,
                    "rng_label": abort_error.turn_context.rng_label,
                }

            metadata["parse_error"] = {
                "success": abort_error.parse_error.parse_result.success,
                "error": abort_error.parse_error.parse_result.error,
                "raw_response": abort_error.parse_error.parse_result.raw_response,
                "reasoning": abort_error.parse_error.parse_result.reasoning,
                "metadata": copy.deepcopy(abort_error.parse_error.parse_result.metadata),
                "candidates": abort_error.parse_error.parse_result.metadata.get("candidates", []),
            }

            metadata.update(self._compute_cost_metadata(ordered_players, cost_baseline))

            match_result = MatchResult(
                winner=None,
                final_state=copy.deepcopy(abort_state),
                events=list(runtime.events),
                seed=runtime.seed,
                metadata=metadata,
            )

            self._dispatch_event(
                EventType.MATCH_END,
                events=runtime.events,
                result=match_result,
            )

            # Preserve abort state for callers and clear console context before propagating
            abort_error.abort_state = copy.deepcopy(abort_state)
            self.event_bus.clear_context("match_id", "phase_index")
            self._current_match_id = None
            self._current_match_index = None
            self._current_match_seed = None
            self._current_phase_index = None
            self.game = None
            self.players = []
            raise

        except MatchForfeitedError as forfeit_error:
            # FORFEIT policy: Match ends with winner determined (sequential path handler)
            match_duration = time.time() - runtime.started_at

            forfeit_state = copy.deepcopy(getattr(forfeit_error, "forfeit_state", {}))
            forfeit_turn = (
                forfeit_error.turn_context.turn_number if forfeit_error.turn_context else 0
            )
            resolved_first_player = self._resolve_first_player_metadata(
                first_player,
                ordered_players,
                player_order,
            )

            metadata = self._build_match_metadata(
                game,
                player_names,
                player_order,
                player_order_source,
                resolved_first_player,
                match_duration,
                runtime,
                False,
                forfeit_turn,
                {},
                0.0,
                batch_ctx,
            )

            metadata["outcome"] = "forfeit"
            metadata["forfeit_reason"] = "parse_failure"
            metadata["forfeiting_player"] = forfeit_error.player_name
            metadata["policy"] = forfeit_error.policy.value
            metadata["forfeit_turn"] = forfeit_turn

            if forfeit_error.turn_context is not None:
                metadata["forfeit_turn_context"] = {
                    "match_id": forfeit_error.turn_context.match_id,
                    "turn_number": forfeit_error.turn_context.turn_number,
                    "phase_index": forfeit_error.turn_context.phase_index,
                    "player": forfeit_error.turn_context.player,
                    "started_at": forfeit_error.turn_context.started_at,
                    "duration": forfeit_error.turn_context.duration,
                    "rng_seed": forfeit_error.turn_context.rng_seed,
                    "rng_label": forfeit_error.turn_context.rng_label,
                }

            # Include full parse_result metadata (reasoning + deep copy)
            metadata["parse_error"] = {
                "success": forfeit_error.parse_error.parse_result.success,
                "error": forfeit_error.parse_error.parse_result.error,
                "raw_response": forfeit_error.parse_error.parse_result.raw_response,
                "reasoning": forfeit_error.parse_error.parse_result.reasoning,
                "metadata": copy.deepcopy(forfeit_error.parse_error.parse_result.metadata),
                "candidates": forfeit_error.parse_error.parse_result.metadata.get("candidates", []),
            }

            metadata.update(self._compute_cost_metadata(ordered_players, cost_baseline))

            match_result = MatchResult(
                winner=forfeit_error.winner,  # Opponent wins
                final_state=copy.deepcopy(forfeit_state),
                events=list(runtime.events),
                seed=runtime.seed,
                metadata=metadata,
            )

            if checkpoint_session is not None:
                checkpoint_session.begin_finalization()

            self._dispatch_event(
                EventType.MATCH_END,
                events=runtime.events,
                result=match_result,
            )
            match_result.events = list(runtime.events)

            # Clear console context and return normally (match completed with winner)
            self.event_bus.clear_context("match_id", "phase_index")
            self._current_match_id = None
            self._current_match_index = None
            self._current_match_seed = None
            self._current_phase_index = None
            self.game = None
            self.players = []

            return match_result

        status = self._safe_status(game, final_state)
        match_duration = time.time() - runtime.started_at
        resolved_first_player = self._resolve_first_player_metadata(
            first_player,
            ordered_players,
            player_order,
        )

        # Build metadata using extracted helper (costs filled after conclusions)
        metadata = self._build_match_metadata(
            game,
            player_names,
            player_order,
            player_order_source,
            resolved_first_player,
            match_duration,
            runtime,
            truncated,
            turn_count,
            {},
            0.0,
            batch_ctx,
        )

        if infra_runtime.mechanic == "simultaneous" and not status.is_over and not truncated:
            metadata["outcome"] = "incomplete"
        team_outcomes = _status_team_outcomes(status, final_state)
        if team_outcomes:
            metadata["team_outcomes"] = team_outcomes

        match_result = MatchResult(
            winner=status.winner,
            final_state=copy.deepcopy(final_state),
            events=list(runtime.events),
            seed=runtime.seed,
            metadata=metadata,
        )

        if status.is_over:
            self._execution_snapshot.terminal_state = copy.deepcopy(final_state)
            self._execution_snapshot.terminal_winner = status.winner
            self._execution_snapshot.terminal_team_outcomes = dict(team_outcomes)

        # Claim the finalization window before any conclusion can run.
        if checkpoint_session is not None:
            checkpoint_session.begin_finalization()

        # Run conclusion phase BEFORE MATCH_END so spectators see reflections
        self._run_conclusion(ordered_players, match_result, runtime)

        # Recompute per-player API cost deltas after conclusions to include reflection spend
        match_result.metadata.update(self._compute_cost_metadata(ordered_players, cost_baseline))

        # Emit MATCH_END after conclusions
        self._dispatch_event(
            EventType.MATCH_END,
            events=runtime.events,
            result=match_result,  # Recorder expects result: MatchResult
        )
        match_result.events = list(runtime.events)

        self.event_bus.clear_context("match_id", "phase_index")
        self._current_match_id = None
        self._current_match_index = None
        self._current_match_seed = None
        self._current_phase_index = None
        self.game = None
        self.players = []
        return match_result

    def _handle_parse_failure(
        self,
        player: "Player",
        error: "ActionParseError",
        turn_context: "TurnContext",
        game: "Game",
        *,
        forced_policy: Optional["ParseFailurePolicy"] = None,
    ) -> "ParseFailurePolicy":
        """
        Handle action parsing failure per SPEC-CONSOLE v0.5.0 §6.11 PF2.

        Steps:
        1. Extract ParseResult from error.parse_result
        2. Emit PLAYER_ACTION_PARSE_FAILED event
        3. Append failure to Recorder (via event subscription)
        4. Call game.on_action_parse_failure() to determine policy
        5. Return policy outcome to caller

        Args:
            player: Player who failed to produce valid action
            error: ActionParseError with embedded ParseResult
            turn_context: Immutable turn context snapshot
            game: Game instance for policy hook

        Returns:
            ParseFailurePolicy enum value (ABORT_MATCH, SKIP_TURN, FORFEIT, RETRY_ONCE)

        Per SPEC-CONSOLE PF2-PF5.
        """

        parse_result = error.parse_result

        # Step 1: Call game hook to determine policy (PF2 step 4)
        from .types import ParseFailurePolicy

        policy = (
            ParseFailurePolicy.ABORT_MATCH
            if parse_result.metadata.get("contract_integrity_error")
            else forced_policy or game.on_action_parse_failure(player.name, error, turn_context)
        )

        # Step 2: Emit PLAYER_ACTION_PARSE_FAILED event with policy (PF2 step 2)
        # IMPORTANT: Emit AFTER hook so policy_outcome is included
        # Schema v1.3: Include prompt metadata (PM1-PM6) in parse failure events
        # Note: Full prompt capture requires player/LLM cooperation - using raw_response as fallback
        snapshot = getattr(self, "_execution_snapshot", None)
        self._dispatch_event(
            EventType.PLAYER_ACTION_PARSE_FAILED,
            events=snapshot.runtime.events if snapshot is not None else None,
            player=player.name,
            match_id=turn_context.match_id,
            turn_number=turn_context.turn_number,
            parse_result={
                "success": parse_result.success,
                "error": parse_result.error,
                "raw_response": parse_result.raw_response,
                "reasoning": parse_result.reasoning,
                "metadata": parse_result.metadata,
                "candidates": parse_result.metadata.get("candidates", []),
            },
            raw_response=parse_result.raw_response,
            policy_outcome=policy.value,  # Include policy chosen by game
            # PM1-PM6: Prompt metadata (schema v1.3)
            prompt_text=parse_result.prompt_text,  # PM1: Full prompt text
            prompt_composition=copy.deepcopy(parse_result.prompt_composition),
            prompt_blocks=parse_result.prompt_blocks,  # PM2: PromptBuilder blocks
            response_text=parse_result.raw_response,  # PM3: LLM response (use raw_response)
            renderer_output=parse_result.renderer_output,
            controller_format=parse_result.controller_format,
            controller_metadata=parse_result.metadata,
            usage_info=parse_result.usage_info,
            provider_call=parse_result.provider_call,
            retries=parse_result.retries,
            retry_durations=parse_result.retry_durations,
            attempt_durations=parse_result.attempt_durations,
            **(
                {"decision_id": turn_context.decision_id, "phase_index": turn_context.phase_index}
                if turn_context.decision_id is not None
                else {}
            ),
        )

        # Step 3: Recorder handles via on_player_action_parse_failed() subscription
        # (Event bus delivers to all subscribers including Recorder)

        # Step 4: Log policy decision (PF5)
        if self.logger:
            self.logger.warning(
                f"Parse failure for {player.name} at turn {turn_context.turn_number}. "
                f"Error: {parse_result.error}. Policy: {policy.value}"
            )

        return policy

    def get_player_action(
        self,
        player_view: Dict[str, Any],
        player: Player,
        game: Game,
        *,
        turn_context: TurnContext,
        extras: Optional[Dict[str, Any]] = None,
        interaction=None,
    ) -> ActionResult:
        """
        Broker a player decision without inspecting game semantics.

        Per SPEC-CONSOLE v0.5.0 §6.11 PF1-PF4, catches ActionParseError and delegates
        to _handle_parse_failure() for policy-based resolution.

        Raises:
            MatchAbortedError: When policy is ABORT_MATCH. Caller MUST emit MATCH_END
                              with metadata["outcome"]="aborted" before propagating (PF4).
        """
        from .types import ActionParseError, MatchAbortedError, ParseFailurePolicy

        if interaction is None:
            from .interaction import resolve_turn_interaction

            config = self.console._config if hasattr(self, "console") else self._config
            interaction = resolve_turn_interaction(game, player, player_view, turn_context, config)
        decision_kwargs = {"interaction": interaction} if interaction is not None else {}
        try:
            action_result = player.decide(
                copy.deepcopy(player_view) if turn_context.decision_id else player_view,
                turn_context=turn_context,
                extras=extras,
                **decision_kwargs,
            )
        except ActionParseError as parse_error:
            # Handle parse failure via game policy (PF1-PF3)
            policy = self._handle_parse_failure(player, parse_error, turn_context, game)

            if policy == ParseFailurePolicy.ABORT_MATCH:
                # PF4: Raise MatchAbortedError (caller emits MATCH_END before propagating)
                raise MatchAbortedError(
                    player_name=player.name,
                    parse_error=parse_error,
                    turn_context=turn_context,
                    policy=policy,
                )
            elif policy == ParseFailurePolicy.SKIP_TURN:
                # Return sentinel ActionResult preserving original ParseResult metadata
                # Must include parser_success=False to maintain contract
                sentinel_metadata = (
                    dict(parse_error.parse_result.metadata)
                    if parse_error.parse_result.metadata
                    else {}
                )
                sentinel_metadata.update(
                    {
                        "parser_success": False,  # Truthful parse status
                        "_skip_turn": True,
                        "parse_error": parse_error.parse_result.error,
                        "policy": "skip_turn",
                        "raw_prompt": parse_error.parse_result.prompt_text,
                        "prompt_blocks": parse_error.parse_result.prompt_blocks,
                        "renderer_output": parse_error.parse_result.renderer_output,
                        "controller_format": parse_error.parse_result.controller_format,
                        "prompt_composition": copy.deepcopy(
                            parse_error.parse_result.prompt_composition
                        ),
                        "controller_metadata": parse_error.parse_result.metadata,
                        "usage_info": parse_error.parse_result.usage_info,
                        "provider_call": parse_error.parse_result.provider_call,
                        "retries": parse_error.parse_result.retries,
                        "retry_durations": parse_error.parse_result.retry_durations,
                        "attempt_durations": parse_error.parse_result.attempt_durations,
                    }
                )
                return ActionResult(
                    action="__SKIP_TURN__",
                    raw_response=parse_error.parse_result.raw_response,
                    reasoning=parse_error.parse_result.reasoning,
                    metadata=sentinel_metadata,
                )
            elif policy == ParseFailurePolicy.FORFEIT:
                if getattr(game, "teams", ()):
                    raise ValueError(
                        "FORFEIT cannot declare an individual winner in a team Match; "
                        "choose ABORT_MATCH, SKIP_TURN or RETRY_ONCE"
                    )
                # Failing player forfeits - opponent wins
                # For 2-player games, winner is the other player
                # For multiplayer (>2), use first opponent (game-specific logic may vary)
                from .types import MatchForfeitedError

                # Get all player names from Console's player list
                all_players = [p.name for p in self.players]
                if turn_context.decision_id and len(all_players) != 2:
                    raise ValueError(
                        "Simultaneous FORFEIT requires exactly two Players in the match; "
                        f"received {len(all_players)}"
                    )
                opponents = [name for name in all_players if name != player.name]
                winner = opponents[0] if opponents else None

                if not winner:
                    raise RuntimeError(
                        f"FORFEIT policy requires at least 2 players, found only {player.name}"
                    )

                raise MatchForfeitedError(
                    player_name=player.name,
                    parse_error=parse_error,
                    turn_context=turn_context,
                    policy=policy,
                    winner=winner,
                )
            elif policy == ParseFailurePolicy.RETRY_ONCE:
                # Track retry budget: only retry once per player per turn
                retry_key = f"{turn_context.match_id}_{turn_context.turn_number}_{player.name}"

                if retry_key in self._retry_budget:
                    # Already retried once - fall back to ABORT_MATCH
                    raise MatchAbortedError(
                        player_name=player.name,
                        parse_error=parse_error,
                        turn_context=turn_context,
                        policy=ParseFailurePolicy.ABORT_MATCH,
                    )

                # Mark this turn as retried
                self._retry_budget[retry_key] = True

                # Retry: call player.decide() again with same inputs
                try:
                    action_result = player.decide(
                        copy.deepcopy(player_view) if turn_context.decision_id else player_view,
                        turn_context=turn_context,
                        extras=extras,
                        **decision_kwargs,
                    )
                    # Retry succeeded - clear retry budget and return result
                    del self._retry_budget[retry_key]
                except ActionParseError as retry_error:
                    # Retry failed - clear budget and fall back to ABORT_MATCH
                    del self._retry_budget[retry_key]

                    # PF1/PF2 compliance: Emit parse failure event for retry failure
                    # Even though we're forcing ABORT_MATCH, we must record the second parse failure
                    self._handle_parse_failure(
                        player,
                        retry_error,
                        turn_context,
                        game,
                        forced_policy=ParseFailurePolicy.ABORT_MATCH,
                    )

                    raise MatchAbortedError(
                        player_name=player.name,
                        parse_error=retry_error,
                        turn_context=turn_context,
                        policy=ParseFailurePolicy.ABORT_MATCH,
                    )
            else:
                raise ValueError(f"Unknown ParseFailurePolicy: {policy}")

        except Exception:
            # SPEC-CONSOLE S5: keep sequential execution aligned with the worker
            # path by preserving the actionable provider/gameplay exception.
            raise

        from .interaction import check_action_result

        check_action_result(action_result, interaction)
        if not isinstance(action_result, ActionResult):
            raise TypeError(
                f"Player {player.name}.decide() must return ActionResult, "
                f"got {type(action_result).__name__}"
            )
        if not action_result.action or not str(action_result.action).strip():
            raise ValueError(
                f"Player {player.name}.decide() returned empty action. "
                f"ActionResult.action must be non-empty."
            )

        return action_result

    def emit_turn(
        self,
        state_before: Dict[str, Any],
        state_after: Dict[str, Any],
        player: str,
        action: ActionResult,
        *,
        turn_context: Any,
        events: Optional[List[Event]] = None,
    ) -> None:
        """Emit turn gameplay event with deep-copied states."""
        if isinstance(turn_context, dict):
            ctx_dict = dict(turn_context)
            phase_index = ctx_dict.get("phase_index", 0)
            match_id = ctx_dict.get("match_id")
            event_turn_context = type(
                "TurnContextAdapter",
                (),
                {"phase_index": phase_index, "to_dict": lambda self: dict(ctx_dict)},
            )()
        else:
            ctx_dict = turn_context.to_dict()
            phase_index = turn_context.phase_index
            match_id = turn_context.match_id
            event_turn_context = turn_context

        self._current_phase_index = phase_index

        # Update EventBus context so GAMEPLAY events include phase_index (E3)
        self.event_bus.update_context(phase_index=phase_index)

        from .event_factory import EventFactory

        payload = (
            EventFactory(str(match_id))
            .turn(
                player=player,
                action=action,
                state_before=state_before,
                state_after=state_after,
                turn_context=event_turn_context,
            )
            .data
        )
        self._dispatch_event(EventType.GAMEPLAY, events=events, **payload)

        # Clear phase_index from EventBus context after emission
        self.event_bus.clear_context("phase_index")
        self._current_phase_index = None

    def emit_event(self, event: Event) -> None:
        """Forward custom game event via the EventBus."""
        payload = copy.deepcopy(event.data)
        self.event_bus.emit(event.type, **payload)

    def log(
        self,
        message: str,
        *,
        level: str = "info",
        player: Optional[str] = None,
        match_id: Optional[str] = None,
        turn_number: Optional[int] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Log structured diagnostic information and emit LOG event."""
        secrets = credential_values(
            *(
                secret
                for player in self.players
                for secret in getattr(player, "_credential_values", ())
            )
        )
        message = redact(message, secrets)
        extra = redact(extra or {}, secrets)
        if self.logger:
            log_method = getattr(self.logger, level, self.logger.info)
            log_method(message, extra=extra)

        self._dispatch_event(
            EventType.LOG,
            events=None,
            message=message,
            level=level,
            player=player,
            match_id=match_id,
            turn_number=turn_number,
            extra=extra or {},
        )

    def close(self) -> None:
        """Cleanup console resources and emit SESSION_END."""
        if self._session_closed:
            return

        try:
            self._dispatch_event(
                EventType.SESSION_END,
                events=None,
                session_id=self.session_state.session_id,
            )
        finally:
            self.session_state.finished_at = time.time()
            for spectator in self._base_spectators:
                self.event_bus.unsubscribe(spectator)
            if self.recorder is not None:
                self.event_bus.unsubscribe(self.recorder)
            self._session_closed = True

    # ------------------------------------------------------------------ #
    # Internal helpers                                                   #
    # ------------------------------------------------------------------ #

    def _setup_monitors(self, config: AgentDeckConfig) -> None:
        """
        Setup console monitors per SPEC-MONITOR v1.0.0 §6.1.

        Invariants:
        - ML2: Auto-attach ProgressMonitor when concurrency > 1 and monitors=None
        - ML3: No default monitor when concurrency == 1
        - ML4: Respect explicit monitors=[] (opt-out)
        - ML5: Inject logger into monitors before subscription
        """
        from ..monitors import ProgressMonitor

        monitors = config.monitors

        # ML2 & ML3: Auto-attach default ProgressMonitor for parallel execution
        if monitors is None:
            if config.concurrency > 1:
                monitors = [ProgressMonitor(mode="normal")]
            else:
                monitors = []

        # ML5: Inject logger into monitors and subscribe to console EventBus
        for monitor in monitors:
            if hasattr(monitor, "logger") and monitor.logger is None:
                monitor.logger = self.logger
            self.console_bus.subscribe(monitor)

    def _setup_runtime_monitors(self, monitors: List[Monitor]) -> None:
        """Attach execution-host observers without changing authored policy."""

        for monitor in monitors:
            if hasattr(monitor, "logger") and monitor.logger is None:
                monitor.logger = self.logger
            self.console_bus.subscribe(monitor)

    def _default_session_factory(
        self,
        config: AgentDeckConfig,
        session: SessionContext,
        seed: int,
    ) -> SessionState:
        return SessionState(
            config=config,
            session_id=session.session_id,
            seed=seed,
            started_at=session.started_at,
            log_directory=session.log_directory,
            record_directory=session.record_directory,
            log_file_levels=list(session.log_file_levels),
        )

    def _emit_session_start(self) -> None:
        if self._session_started:
            return
        self.event_bus.update_context(session_id=self.session_state.session_id)
        self._dispatch_event(
            EventType.SESSION_START,
            events=None,
            session_id=self.session_state.session_id,
            seed=self.session_state.seed,
            log_directory=self.session_state.log_directory,
            record_directory=self.session_state.record_directory,
        )
        self._session_started = True

    def _next_batch_id(self) -> str:
        return f"batch_{uuid.uuid4().hex[:8]}"

    def _is_default_fairness_policy(self) -> bool:
        return (
            self._config.pairing_policy == "none"
            and self._config.first_player_policy == "random"
            and self._config.fixed_first_player_index == 0
        )

    def _build_fairness_policy_metadata(
        self,
        *,
        match_index: Optional[int] = None,
        player_order: Optional[List[int]] = None,
        first_player: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        metadata: Dict[str, Any] = {
            "pairing_policy": self._config.pairing_policy,
            "first_player_policy": self._config.first_player_policy,
        }
        if self._config.first_player_policy == "fixed":
            metadata["fixed_first_player_index"] = self._config.fixed_first_player_index
        if match_index is not None:
            metadata["match_index"] = match_index
        if self._config.pairing_policy == "paired_side_swap" and match_index is not None:
            metadata["pair_index"] = match_index // 2
            metadata["side_swap"] = bool(match_index % 2)
        if player_order is not None:
            metadata["effective_player_order"] = list(player_order)
        if first_player is not None:
            metadata["effective_first_player"] = copy.deepcopy(first_player)
        return metadata

    def _derive_match_seed(self, base_seed: Optional[int], index: int) -> Optional[int]:
        if base_seed is None:
            return None
        if self._config.pairing_policy == "paired_side_swap":
            return base_seed + (index // 2)
        return base_seed + index

    def _validate_player_list(self, original: List[Player], game_returned: List[Player]) -> None:
        """
        Validate that game.get_player_order() returned a valid player list (H4).

        Args:
            original: Original player list passed to game
            game_returned: Player list returned by game.get_player_order()

        Raises:
            ValueError: If returned list is invalid
        """
        if not isinstance(game_returned, list):
            raise ValueError("Game.get_player_order() must return a list of the provided Players")
        if not all(isinstance(player, Player) for player in game_returned):
            raise ValueError("Game.get_player_order() must return the provided Player instances")
        # Check length
        if len(game_returned) != len(original):
            raise ValueError(
                f"Game returned player list with {len(game_returned)} players but expected {len(original)}"
            )

        # Check for duplicates FIRST (before instance check)
        returned_set = set(id(p) for p in game_returned)
        if len(returned_set) != len(game_returned):
            # Find the duplicate
            seen = set()
            for p in game_returned:
                if p.name in seen:
                    raise ValueError(f"Game returned duplicate player: {p.name}")
                seen.add(p.name)

        # Check for same player instances (not just names)
        original_set = set(id(p) for p in original)
        if original_set != returned_set:
            raise ValueError(
                "Game returned different Player instances than provided. "
                "Must return same instances in possibly different order."
            )

    def _shuffle_players(self, players: List[Player], rng: RandomGenerator) -> List[Player]:
        """
        Shuffle player list using Fisher-Yates algorithm with provided RNG.

        Args:
            players: Original player list
            rng: RandomGenerator for deterministic shuffling

        Returns:
            New list with shuffled players (original list unchanged)
        """
        shuffled = list(players)  # Copy to avoid mutating input
        for i in range(len(shuffled) - 1, 0, -1):
            j = rng.randint(0, i)  # RandomGenerator.randint(a, b) inclusive
            shuffled[i], shuffled[j] = shuffled[j], shuffled[i]
        return shuffled

    def _apply_console_fairness_policy(
        self,
        players: List[Player],
        rng: RandomGenerator,
        *,
        match_index: int,
    ) -> List[Player]:
        if not players:
            return []

        if self._config.first_player_policy == "random":
            ordered_players = self._shuffle_players(players, rng)
        elif self._config.first_player_policy == "fixed":
            if self._config.fixed_first_player_index >= len(players):
                raise ValueError("fixed_first_player_index must be less than the number of players")
            fixed_player = players[self._config.fixed_first_player_index]
            ordered_players = [fixed_player] + [
                player
                for idx, player in enumerate(players)
                if idx != self._config.fixed_first_player_index
            ]
        else:  # alternating
            base_index = (
                match_index // 2
                if self._config.pairing_policy == "paired_side_swap"
                else match_index
            )
            offset = base_index % len(players)
            ordered_players = list(players[offset:]) + list(players[:offset])

        if self._config.pairing_policy == "paired_side_swap":
            if len(players) != 2:
                raise ValueError("pairing_policy='paired_side_swap' requires exactly 2 players")
            if match_index % 2 == 1:
                ordered_players = [ordered_players[1], ordered_players[0]]

        return ordered_players

    def _create_match_runtime(self, seed: Optional[int]) -> MatchExecutionContext:
        """Create lightweight execution context for tracking match metadata."""
        if seed is not None:
            rng = RandomGenerator(seed)
        else:
            self._match_counter += 1
            rng = self._rng.fork(f"match-{self._match_counter}")
        match_id = f"match_{uuid.uuid4().hex[:8]}"
        return MatchExecutionContext(
            match_id=match_id,
            seed=seed if seed is not None else rng.seed,
            rng=rng,
            started_at=time.time(),
        )

    def _create_infrastructure_runtime(
        self,
        game: Game,
        exec_ctx: MatchExecutionContext,
        previous_match_result: Optional[MatchResult] = None,
    ) -> MatchRuntime:
        """
        Create MatchRuntime infrastructure context for game.run().

        Bundles all infrastructure (events, recorder, RNG, logging) into single
        object that games/mechanics use as exclusive gateway (per SPEC-MATCH-RUNTIME).

        Args:
            game: Game instance (for validation hooks)
            exec_ctx: Execution metadata (match_id, seed, rng, etc.)
            previous_match_result: Previous match result for stateful ordering

        Returns:
            MatchRuntime instance ready for game.run(runtime, players)
        """
        # Create MatchRuntime (infrastructure context) with all required fields
        infrastructure = MatchRuntime(
            console=self,
            game=game,
            match_id=exec_ctx.match_id,
            session_id=self.session_state.session_id,
            batch_id=self._current_batch_id or "unknown",
            seed=exec_ctx.seed or 0,
            max_turns=self.max_turns,
            recorder=self.recorder,
            logger=self.logger,
            rng=exec_ctx.rng,
            previous_match_result=previous_match_result,
            events_list=exec_ctx.events,  # TL6: for replay parity
        )
        exec_ctx.infrastructure = infrastructure
        return infrastructure

    def _prepare_players(self, players: List[Player]) -> None:
        for player in players:
            if hasattr(player, "reset_conversation"):
                player.reset_conversation()
            conversation = ConversationManager(player_name=player.name, event_bus=self.event_bus)
            if hasattr(player, "bind_conversation_manager"):
                player.bind_conversation_manager(conversation)
            if hasattr(player, "logger"):
                player.logger = self.logger
            if hasattr(player, "bind_provider_call_journal"):
                player.bind_provider_call_journal(self.provider_call_journal)

    def _run_handshake(
        self,
        game: Game,
        players: List[Player],
        runtime: MatchExecutionContext,
        infra_runtime: MatchRuntime,
        game_state: Dict[str, Any],
    ) -> Dict[str, Any]:
        state = copy.deepcopy(game_state)
        player_names = [p.name for p in players]
        for player in players:
            from .interaction import phase_protocol

            context = HandshakeContext(
                match_id=runtime.match_id,
                player_name=player.name,
                opponent_names=[name for name in player_names if name != player.name],
                game_name=game.__class__.__name__,
                seed=runtime.seed,
                handshake_template_id="default",
                metadata={
                    "interaction_protocol": phase_protocol(game, player, "handshake", self._config),
                    "game_instructions": getattr(game, "instructions", ""),
                    "allowed_actions": getattr(game, "allowed_actions", []),
                    "default_handshake_template": getattr(game, "default_handshake_template", None),
                },
            )
            if (context.metadata or {}).get("interaction_protocol") == "contract-v1":
                from .interaction import require_native_lifecycle

                require_native_lifecycle(player, "handshake")
            bundle = player.build_handshake_bundle(context)
            from .interaction import check_handshake_bundle

            interaction = check_handshake_bundle(bundle, context)
            prompt_blocks = [
                {
                    "key": block.key,
                    "content": block.content,
                    "metadata": block.metadata if block.metadata else {},
                }
                for block in bundle.blocks
            ]
            controller_format = (
                (bundle.metadata.get("composition") or {}).get("inputs") or {}
            ).get("handshake_controller_format")

            self._dispatch_event(
                EventType.PLAYER_HANDSHAKE_START,
                events=runtime.events,
                player=player.name,
                match_id=runtime.match_id,
                prompt_text=bundle.text,
                prompt_composition=copy.deepcopy(bundle.metadata.get("composition")),
                prompt_blocks=prompt_blocks,
                controller_format=controller_format,
            )

            try:
                response = player.execute_handshake(bundle, context)
            except PlayerResponseUnavailableError as unavailable:
                self._dispatch_event(
                    EventType.PLAYER_HANDSHAKE_ABORT,
                    events=runtime.events,
                    player=player.name,
                    accepted=False,
                    normalized_response=None,
                    response_text=None,
                    controller_metadata={
                        "response_available": False,
                        "failure_kind": "provider_response_unavailable",
                    },
                    controller_format=controller_format,
                    prompt_text=bundle.text,
                    prompt_composition=copy.deepcopy(bundle.metadata.get("composition")),
                    prompt_blocks=prompt_blocks,
                    renderer_output=None,
                    usage_info=None,
                    provider_call=unavailable.provider_call,
                    retries=unavailable.retries,
                    retry_durations=unavailable.retry_durations,
                    attempt_durations=unavailable.attempt_durations,
                    reason=str(unavailable),
                )
                raise HandshakeUnavailableError(
                    error=unavailable,
                    abort_state=state,
                ) from unavailable
            response_text = response.response_text
            usage_info = response.usage_info

            result = (
                interaction.contract.validate_handshake(response_text, context)
                if interaction
                else player.controller.validate_handshake(response_text, context=context)
            )
            controller_metadata = result.metadata or {}
            normalized_response = result.normalized_response
            if normalized_response is None and result.accepted:
                normalized_response = result.raw_response or response_text

            if not result.accepted:
                self._dispatch_event(
                    EventType.PLAYER_HANDSHAKE_ABORT,
                    events=runtime.events,
                    player=player.name,
                    accepted=False,
                    normalized_response=normalized_response,
                    response_text=response_text,
                    controller_metadata=controller_metadata,
                    controller_format=controller_format,
                    prompt_text=bundle.text,
                    prompt_composition=copy.deepcopy(bundle.metadata.get("composition")),
                    prompt_blocks=prompt_blocks,
                    renderer_output=None,
                    usage_info=usage_info,
                    provider_call=response.provider_call,
                    retries=response.retries,
                    retry_durations=response.retry_durations,
                    attempt_durations=response.attempt_durations,
                    reason=result.reason,
                )
                raise HandshakeRejectedError(
                    player_name=player.name,
                    reason=result.reason,
                    abort_state=state,
                )

            try:
                updated_state = game.on_handshake_complete(state, player.name, result)
                if updated_state is not None:
                    state = updated_state
                infra_runtime.initial_state = state
            finally:
                self._dispatch_event(
                    EventType.PLAYER_HANDSHAKE_COMPLETE,
                    events=runtime.events,
                    player=player.name,
                    accepted=True,
                    normalized_response=normalized_response or "",
                    response_text=response_text,
                    controller_metadata=controller_metadata,
                    controller_format=controller_format,
                    prompt_text=bundle.text,
                    prompt_composition=copy.deepcopy(bundle.metadata.get("composition")),
                    prompt_blocks=prompt_blocks,
                    renderer_output=None,
                    usage_info=usage_info,
                    provider_call=response.provider_call,
                    retries=response.retries,
                    retry_durations=response.retry_durations,
                    attempt_durations=response.attempt_durations,
                )

        runtime.handshake_completed = True
        return state

    def _run_conclusion(
        self,
        players: List[Player],
        match_result: MatchResult,
        runtime: MatchExecutionContext,
    ) -> None:
        match_ctx = PlayerMatchContext(
            match_id=runtime.match_id,
            players=[player.name for player in players],
            game_name=match_result.metadata.get("game", ""),
            seed=runtime.seed,
            handshake_completed=runtime.handshake_completed,
            rng_info={"seed": runtime.seed},
        )
        concluding_player = None
        conclusion_reflection: Optional[str] = None

        policy = self._config.conclusion
        concluding_players = _resolve_concluding_players(policy, players, match_result.winner)
        if not concluding_players:
            return

        game = self.game
        if game is None:
            raise RuntimeError("Conclusion requires an active Game")
        if game.status(match_result.final_state).is_over:
            concluding_player = game.requires_conclusion(match_result.final_state)

        concluding_names = {p.name for p in concluding_players}
        if concluding_player and concluding_player not in concluding_names:
            logger = getattr(self, "logger", None)
            if logger:
                logger.debug(
                    f"Ignoring requires_conclusion='{concluding_player}' not in policy set"
                )
            concluding_player = None

        outcome_text = _format_match_outcome(match_result.winner, match_result.metadata)

        if concluding_player:
            target = next((p for p in concluding_players if p.name == concluding_player), None)
            if target is None:
                raise ValueError(
                    f"{game.__class__.__name__}.requires_conclusion returned unknown player '{concluding_player}'"
                )

            prompt = game.get_conclusion_prompt(concluding_player, match_result.final_state)
            match_ctx.conclusion_prompt = prompt
            conclusion_reflection = target.conclude(match_result, match_context=match_ctx)
            parsed = game.parse_conclusion(concluding_player, conclusion_reflection)
            match_result.final_state = game.on_conclusion_received(
                match_result.final_state, concluding_player, parsed
            )

        for player in concluding_players:
            if player.name == concluding_player:
                reflection = conclusion_reflection
            else:
                match_ctx.conclusion_prompt = None
                reflection = player.conclude(match_result, match_context=match_ctx)

            prompt_payload = player._get_last_exchange("conclusion") or {}
            _require_conclusion_prompt_payload(player, prompt_payload)
            reflection_text = reflection or ""
            controller_metadata = prompt_payload.get("controller_metadata") or {}
            prompt_text = prompt_payload.get("prompt_text") or ""
            self._dispatch_event(
                EventType.PLAYER_CONCLUSION,
                events=runtime.events,
                player=player.name,
                reflection_text=reflection_text,
                outcome=outcome_text,
                prompt_text=prompt_text,
                prompt_blocks=prompt_payload.get("prompt_blocks", []),
                response_text=prompt_payload.get("response_text", reflection_text),
                renderer_output=prompt_payload.get("renderer_output", {}),
                controller_format=prompt_payload.get("controller_format", ""),
                controller_metadata=controller_metadata,
                usage_info=prompt_payload.get("usage_info"),
                provider_call=prompt_payload.get("provider_call"),
                prompt_composition=copy.deepcopy(prompt_payload.get("prompt_composition")),
            )

    def _safe_status(self, game: Game, state: Dict[str, Any]) -> GameStatus:
        return game.status(state)

    def _dispatch_event(
        self,
        event_type: EventType,
        *,
        events: Optional[List[Event]],
        **payload: Any,
    ) -> None:
        """Send event through EventBus and optionally capture snapshot."""
        # Redact known credentials only in observation copies, never in live
        # Player/Game objects or the actual response-source input.
        secrets = tuple(
            secret
            for player in self.players
            for secret in getattr(player, "_credential_values", ())
        )
        payload = redact(payload, secrets)

        # Selectively deepcopy payload, excluding objects that may contain unpicklable elements
        # (e.g., Player objects with OpenAI clients containing thread locks)
        event_payload: Dict[str, Any] = {}
        for key, value in payload.items():
            # Don't deepcopy Player, Game, or Spectator objects - they're read-only in events
            if isinstance(value, (Player, Game, Spectator)):
                event_payload[key] = value
            # Don't deepcopy lists of Player/Game/Spectator objects
            elif (
                isinstance(value, list)
                and value
                and isinstance(value[0], (Player, Game, Spectator))
            ):
                event_payload[key] = value
            else:
                event_payload[key] = copy.deepcopy(value)

        emitted_event = self.event_bus._make_event(event_type, **event_payload)
        if events is not None:
            events.append(self._make_event_snapshot(emitted_event))
        self.event_bus._emit_event(emitted_event)
        if event_type in (EventType.MATCH_END, EventType.MATCH_END.value):
            self._total_matches += 1
        if event_type == EventType.GAMEPLAY and self._current_match_index is not None:
            turn_context = event_payload.get("turn_context") or {}
            action = event_payload.get("action") or {}
            self._emit_console_event(
                EventType.CONSOLE_WORKER_TURN,
                {
                    "worker_id": self._current_match_index,
                    "match_index": self._current_match_index,
                    "match_id": str(event_payload.get("match_id") or ""),
                    "seed": self._current_match_seed,
                    "turn_number": int(turn_context.get("turn_number") or 0),
                    "phase_index": int(event_payload.get("phase_index") or 0),
                    "player": str(event_payload.get("player") or ""),
                    "action": str(action.get("value") or ""),
                    "state_before": copy.deepcopy(event_payload.get("state_before") or {}),
                    "state_after": copy.deepcopy(event_payload.get("state_after") or {}),
                },
            )

    def _make_event_snapshot(self, emitted_event: Event) -> Event:
        """Snapshot the emitted facts without generating a second clock."""
        context = copy.deepcopy(emitted_event.context)
        payload = emitted_event.data

        # Selectively deepcopy payload for snapshot, excluding unpicklable objects
        snapshot_data = {}
        for key, value in payload.items():
            if isinstance(value, (Player, Game, Spectator)):
                # For Player/Game/Spectator objects, just store the name/class
                if hasattr(value, "name"):
                    snapshot_data[key] = value.name
                else:
                    snapshot_data[key] = value.__class__.__name__
            elif (
                isinstance(value, list)
                and value
                and isinstance(value[0], (Player, Game, Spectator))
            ):
                # For lists of Player/Game/Spectator, store their names
                snapshot_data[key] = [
                    getattr(item, "name", item.__class__.__name__) for item in value
                ]
            else:
                snapshot_data[key] = copy.deepcopy(value)

        return Event(
            type=emitted_event.type,
            data=snapshot_data,
            context=context,
            timestamp=emitted_event.timestamp,
            duration=emitted_event.duration,
        )

    def _emit_console_event(self, event_type: EventType, payload: Dict[str, Any]) -> None:
        """
        Emit console event to console EventBus (SPEC-MONITOR v1.0.0 §6.2).

        Console events are:
        - Live (emitted immediately, not buffered)
        - Not replayed (monitors see them once, during execution)
        - Isolated from match EventBus (spectators don't receive them)

        Per SPEC-MONITOR §6.3 EI4 / §8.1, monitor exceptions are routed through
        the session logger (AgentDeckLogger) which was injected into console_bus
        during Console.__init__ to provide proper session/batch context.

        Args:
            event_type: Console event type (CONSOLE_*)
            payload: Event data payload
        """
        self.console_bus.emit(event_type, **payload)
