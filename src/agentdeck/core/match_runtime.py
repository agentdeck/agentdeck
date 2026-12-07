"""
MatchRuntime: Per-match infrastructure context for game mechanics.

Implements the canonical contract per:
- SPEC-MATCH-RUNTIME v1.0.0 §4 (Public API)
- SPEC-MATCH-RUNTIME v1.0.0 §5 (Invariants & Guarantees MR1-MR4)

Key responsibilities:
- Encapsulate per-match state (session_id, batch_id, match_id, seed, RNG)
- Emit lifecycle + gameplay events on behalf of mechanics
- Collect prompt/response/action metadata for recorder and cost tracking
- Execute parse-failure policies defined by games
- Provide helpers for validation, logging, and future features (checkpointing)

Critical invariants:
- MR1: Runtime Isolation - one runtime per match, no shared state
- MR2: Recorder Consistency - record_turn flushes in order
- MR3: Parse Failure Integrity - emit event, log, update recorder, return policy
- MR4: RNG Traceability - fork labels recorded in debug logs
"""

from __future__ import annotations

import copy
import json
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from .types import (
    ActionParseError,
    ActionResult,
    EventType,
    LogLevel,
    ParseFailurePolicy,
    PromptBlock,
    RandomGenerator,
    TurnContext,
)

if TYPE_CHECKING:
    from .base.game import Game
    from .base.player import Player
    from .console import Console, _MatchWorker
    from .logging import AgentDeckLogger
    from .recorder import Recorder


class MatchRuntime:
    """
    Per-match infrastructure context that Console passes to game.run(runtime, players).

    Mechanics use this as the exclusive gateway for event emission, recorder writes,
    RNG usage, parse-failure handling, and state validation. This prevents duplication
    of orchestration logic across different mechanics (turn-based, simultaneous, realtime).

    Example usage (from TurnLoop):
        >>> runtime = MatchRuntime(
        ...     console=console,
        ...     game=game,
        ...     match_id="match_1234",
        ...     session_id="session_1234",
        ...     batch_id="batch_1234",
        ...     seed=42,
        ...     max_turns=1000,
        ...     recorder=console.recorder,
        ...     logger=console.logger,
        ...     rng=match_rng,
        ... )
        >>> # Emit events
        >>> runtime.emit_event(EventType.TURN_START, player=player_name, turn=1)
        >>> # Record turn
        >>> runtime.record_turn(
        ...     player=player_name,
        ...     state_before=state_before,
        ...     state_after=state_after,
        ...     action=action_result,
        ...     turn_context=turn_ctx,
        ...     prompt_blocks=prompt_blocks,
        ... )
        >>> # Fork RNG
        >>> turn_rng = runtime.fork_rng(f"turn_{turn_number}")
        >>> # Handle parse failure
        >>> policy = runtime.handle_parse_failure(player, error, turn_context=turn_ctx)

    See SPEC-MATCH-RUNTIME.md §6 for complete usage pattern.
    """

    def __init__(
        self,
        *,
        console: Console | _MatchWorker,
        game: Game,
        match_id: str,
        session_id: str,
        batch_id: str,
        seed: int,
        max_turns: int,
        recorder: Optional[Recorder],
        logger: Optional[AgentDeckLogger],
        rng: RandomGenerator,
        previous_match_result: Optional[Any] = None,
        events_list: Optional[List] = None,
        initial_state: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Create a new MatchRuntime instance.

        Args:
            console: Console instance (provides access to EventBus and parse-failure helper)
            game: Game instance (for validation and parse-failure policy hooks)
            match_id: Unique match identifier
            session_id: Session identifier
            batch_id: Batch identifier
            seed: Match seed for reproducibility
            max_turns: Maximum turns before truncation
            recorder: Recorder instance for capturing dialogue
            logger: Logger instance for structured logging
            rng: Match-specific RNG (base for all forks)
            previous_match_result: Previous match result for stateful ordering (optional)
            events_list: MatchExecutionContext.events list for replay parity (TL6)

        Note:
            Console creates one runtime per match. Mechanics never touch EventBus directly -
            runtime forwards everything via console.
        """
        self._console = console
        self._game = game
        self._match_id = match_id
        self._session_id = session_id
        self._batch_id = batch_id
        self._seed = seed
        self._max_turns = max_turns
        self._recorder = recorder
        self._logger = logger
        self._rng = rng
        self._previous_match_result = previous_match_result
        self._events_list = events_list if events_list is not None else []
        self._initial_state = initial_state
        self._mechanic: Optional[str] = None
        self._last_committed_state: Optional[Dict[str, Any]] = None
        self._decisions: Dict[str, Dict[str, Any]] = {}
        self._resolved_phases: set[int] = set()

    @property
    def mechanic(self) -> Optional[str]:
        """Mechanic identified by the executing helper, including before its first call."""
        return self._mechanic

    @property
    def match_id(self) -> str:
        """Match identifier."""
        return self._match_id

    @property
    def session_id(self) -> str:
        """Session identifier."""
        return self._session_id

    @property
    def batch_id(self) -> str:
        """Batch identifier."""
        return self._batch_id

    @property
    def seed(self) -> int:
        """Match seed."""
        return self._seed

    @property
    def max_turns(self) -> int:
        """Maximum turns before truncation."""
        return self._max_turns

    @property
    def initial_state(self) -> Optional[Dict[str, Any]]:
        """Optional precomputed game state to seed mechanics."""
        return self._initial_state

    @initial_state.setter
    def initial_state(self, state: Optional[Dict[str, Any]]) -> None:
        self._initial_state = state

    @property
    def events(self) -> List:
        """Events list for replay parity (TL6 - exposes exec_ctx.events)."""
        return self._events_list if self._events_list is not None else []

    @property
    def previous_match_result(self) -> Optional[Any]:
        """Previous match result for stateful ordering."""
        return self._previous_match_result

    def emit_event(self, event_type: str | EventType, /, **data: Any) -> None:
        """
        Emit lifecycle or gameplay event with pre-populated context.

        Emits events via console.event_bus with session_id/batch_id/match_id context.
        Mechanics MUST use this for all GAMEPLAY + custom events.

        Args:
            event_type: Event type (EventType enum value or string)
            **data: Additional event payload fields

        Example:
            >>> runtime.emit_event(EventType.TURN_START, player="Alice", turn_number=1)
            >>> runtime.emit_event("card_drawn", player="Bob", card="Ace of Spades")

        Notes:
            - Lifecycle ordering and mechanic metadata are enforced by mechanics.
            - EventBus handles context enrichment (session/batch/match IDs).
        """
        # Preserve the mechanic's phase on domain events as well as GAMEPLAY.
        bus = self._console.event_bus
        previous_context = dict(bus._base_context)
        if data.get("phase_index") is not None:
            bus.update_context(phase_index=data["phase_index"])
        try:
            dispatch = getattr(self._console, "_dispatch_event", None)
            capture = event_type not in (EventType.LOG, EventType.LOG.value)
            if callable(dispatch):
                dispatch(event_type, events=self._events_list if capture else None, **data)
            else:
                event = bus.emit(event_type, **data)
                if self._events_list is not None and capture:
                    self._events_list.append(copy.deepcopy(event))
        finally:
            bus._base_context.clear()
            bus._base_context.update(previous_context)

    def record_turn(
        self,
        *,
        player: str,
        state_before: Dict[str, Any],
        state_after: Dict[str, Any],
        action: ActionResult,
        turn_context: TurnContext,
        prompt_blocks: Optional[List[PromptBlock]] = None,
    ) -> None:
        """
        Emit canonical GAMEPLAY event for turn recording (TL4, MR2, PM1-PM6).

        Per SPEC-GAME-MECHANIC-TURN-BASED v2.0.0 TL4 and SPEC-MATCH-RUNTIME §4.3,
        this builds and emits a GAMEPLAY event containing turn data with complete
        prompt metadata (PM1-PM6), ensuring Recorder and spectators receive the
        full transcript via the event bus.

        Automatically extracts interaction metadata from ActionResult:
        - response_text: from action metadata or ActionResult.raw_response
        - controller metadata and usage_info: from action.metadata
        - prompt_blocks: from action.metadata if available, or explicit parameter

        Args:
            player: Player name
            state_before: Game state before action applied
            state_after: Game state after action applied
            action: Parsed action result (metadata becomes the canonical interaction)
            turn_context: Turn metadata (turn_number, match_id, timestamps, etc.)
            prompt_blocks: Optional explicit prompt blocks (if not in action.metadata)

        Invariants:
            - MR2: Emits GAMEPLAY event via runtime event bus
            - TL4: Every successful player.decide produces GAMEPLAY event
            - PM1-PM6: Always includes response text and available metadata
        """
        from .types import EventType
        from .event_factory import EventFactory

        event = EventFactory(turn_context.match_id).turn(
            mechanic=getattr(self._game, "mechanic", "custom"),
            player=player,
            action=action,
            state_before=state_before,
            state_after=state_after,
            turn_context=turn_context,
            prompt_blocks=prompt_blocks,
        )
        self._emit_gameplay(event.data, turn_context.phase_index)

    def get_player_action(
        self,
        player_view: Dict[str, Any],
        player: Player,
        *,
        turn_context: TurnContext,
        extras: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        """Use the shared Player/Controller policy broker for this runtime's Game."""
        return self._console.get_player_action(
            player_view,
            player,
            self._game,
            turn_context=turn_context,
            extras=extras,
        )

    def record_decision(
        self,
        *,
        player: str,
        state: Dict[str, Any],
        action: ActionResult,
        turn_context: TurnContext,
        decision_id: str,
    ) -> None:
        """Capture one simultaneous slot before another call or joint resolution."""
        from .event_factory import EventFactory

        if not isinstance(decision_id, str) or not decision_id:
            raise ValueError("A simultaneous decision requires a nonempty decision_id")
        if decision_id in self._decisions:
            raise ValueError(f"Duplicate simultaneous decision_id: {decision_id!r}")
        if turn_context.match_id != self.match_id or turn_context.player != player:
            raise ValueError("Decision context must identify this match and Player")
        if turn_context.decision_id not in (None, decision_id):
            raise ValueError("Decision context and decision_id disagree")
        if turn_context.phase_index in self._resolved_phases:
            raise ValueError("Cannot record a decision for an already resolved phase")
        if any(
            decision["phase_index"] == turn_context.phase_index and decision["player"] == player
            for decision in self._decisions.values()
        ):
            raise ValueError(f"Duplicate decision slot for Player {player!r}")
        event = EventFactory(self.match_id).decision(
            player=player,
            action=action,
            state=state,
            turn_context=turn_context,
            decision_id=decision_id,
        )
        json.dumps(event.data, allow_nan=False)
        self._emit_gameplay(event.data, turn_context.phase_index)
        self._decisions[decision_id] = {
            "phase_index": turn_context.phase_index,
            "player": player,
            "skipped": event.data["decision_status"] == "skipped",
            "state": copy.deepcopy(event.data["state_before"]),
        }

    def record_phase_resolution(
        self,
        *,
        phase_index: int,
        participants: List[str],
        decision_ids: List[str],
        skipped_players: List[str],
        state_before: Dict[str, Any],
        state_after: Dict[str, Any],
        rng_label: str,
    ) -> None:
        """Publish a joint commit whose references account for every selected slot."""
        from .event_factory import EventFactory

        if phase_index in self._resolved_phases:
            raise ValueError(f"Phase {phase_index} is already resolved")
        if (
            not participants
            or len(participants) != len(set(participants))
            or len(decision_ids) != len(participants)
            or len(decision_ids) != len(set(decision_ids))
        ):
            raise ValueError("Resolution requires one distinct decision for every participant")
        phase_decisions = {
            identity
            for identity, decision in self._decisions.items()
            if decision["phase_index"] == phase_index
        }
        if set(decision_ids) != phase_decisions:
            raise ValueError("Resolution must reference all and only decisions from its phase")
        public_before = EventFactory._public_state_snapshot(state_before)
        expected_skipped = []
        for player, identity in zip(participants, decision_ids):
            decision = self._decisions[identity]
            if decision["player"] != player or decision["state"] != public_before:
                raise ValueError("Resolution references disagree with its participants or snapshot")
            if decision["skipped"]:
                expected_skipped.append(player)
        if skipped_players != expected_skipped:
            raise ValueError("Resolution skipped_players must match its recorded skipped slots")
        event = EventFactory(self.match_id).phase_resolution(
            phase_index=phase_index,
            participants=participants,
            decision_ids=decision_ids,
            skipped_players=skipped_players,
            state_before=state_before,
            state_after=state_after,
            rng_label=rng_label,
        )
        json.dumps(event.data, allow_nan=False)
        if hasattr(self._console, "_current_phase_index"):
            self._console._current_phase_index = phase_index
        # Publication can invoke user callbacks that interrupt execution. The
        # validated transition is already committed when observers can see it.
        self._last_committed_state = copy.deepcopy(state_after)
        self._resolved_phases.add(phase_index)
        self.emit_event(EventType.PHASE_RESOLVED, **event.data)

    def _emit_gameplay(self, payload: Dict[str, Any], phase_index: int) -> None:
        """Share canonical gameplay dispatch for sequential turns and collected slots."""

        # Update Console's phase tracking so MATCH_END/other events get correct context
        if hasattr(self._console, "_current_phase_index"):
            self._console._current_phase_index = phase_index

        # Temporarily update EventBus context so Event.context carries phase index
        self._console.event_bus.update_context(phase_index=phase_index)
        try:
            # Emit via runtime event bus (not directly to recorder)
            self.emit_event(EventType.GAMEPLAY, **payload)

        finally:
            self._console.event_bus.clear_context("phase_index")

    def handle_parse_failure(
        self,
        player: Player,
        error: ActionParseError,
        *,
        turn_context: TurnContext,
    ) -> ParseFailurePolicy:
        """
        Invoke shared parse-failure policy pipeline.

        Calls console's parse-failure helper which:
        1. Emits PLAYER_ACTION_PARSE_FAILED event
        2. Records failure in recorder
        3. Logs warning
        4. Invokes game.on_action_parse_failure() to get policy
        5. Returns policy outcome

        Args:
            player: Failing player instance
            error: ActionParseError with embedded ParseResult
            turn_context: Immutable turn metadata snapshot

        Returns:
            ParseFailurePolicy enum (ABORT_MATCH, SKIP_TURN, FORFEIT, RETRY_ONCE)

        Invariants:
            - MR3: Parse Failure Integrity - MUST emit event, log, record, return policy
            - Mechanics SHOULD prefer runtime helpers over console internals

        Example:
            >>> try:
            ...     action = player.decide(...)
            ... except ActionParseError as e:
            ...     policy = runtime.handle_parse_failure(player, e, turn_context=ctx)
            ...     if policy == ParseFailurePolicy.ABORT_MATCH:
            ...         raise MatchTerminationError(...)
            ...     elif policy == ParseFailurePolicy.SKIP_TURN:
            ...         continue  # Skip to next turn
        """
        # MR3: Pass game context to console helper
        return self._console._handle_parse_failure(
            player=player,
            error=error,
            turn_context=turn_context,
            game=self._game,
        )

    def fork_rng(self, label: str) -> RandomGenerator:
        """
        Return deterministic RNG fork tagged by label for debugging.

        Mechanics MUST call fork_rng whenever randomness is required (setup, per-turn,
        tie-breakers). Ensures reproducibility across sequential and parallel runs.

        Args:
            label: Debug label for tracing randomness sources (e.g., "setup", "turn_5")

        Returns:
            RandomGenerator fork (child of match RNG)

        Invariants:
            - MR4: RNG Traceability - fork label recorded in debug logs
            - Ensures reproducibility per SPEC-PARALLEL

        Example:
            >>> setup_rng = runtime.fork_rng("setup")
            >>> state = game.setup(players, seed=setup_rng.seed)
            >>> for turn in range(1, max_turns + 1):
            ...     turn_rng = runtime.fork_rng(f"turn_{turn}")
            ...     state = game.update(state, player, action, rng=turn_rng)
        """
        # Log fork for traceability (MR4)
        if self._logger:
            self._logger.debug(
                f"RNG fork: {label} (match_id={self._match_id}, base_seed={self._seed})"
            )

        # Fork the RNG
        return self._rng.fork(label)

    def validate_state(self, state: Dict[str, Any]) -> None:
        """
        Call game.validate_state if implemented; raise ValueError on failure.

        Mechanics SHOULD call after setup and each update. Runtime may enforce
        periodic validation (configurable via console).

        Args:
            state: Current game state to validate

        Raises:
            ValueError: If game.validate_state() raises or validation fails

        Example:
            >>> state = game.setup(players, seed=runtime.fork_rng("setup").seed)
            >>> runtime.validate_state(state)  # Validate initial state
            >>> state = game.update(state, player, action, rng=turn_rng)
            >>> runtime.validate_state(state)  # Validate after update
        """
        try:
            self._game.validate_state(state)
        except Exception as e:
            # Log validation failure with context
            if self._logger is not None:
                self._logger.error(
                    f"State validation failed (match_id={self._match_id}, game={self._game.__class__.__name__}): {e}",
                    error=e,
                )
            raise

    def log(
        self,
        message: str,
        level: LogLevel = LogLevel.INFO,
        **extra: Any,
    ) -> None:
        """
        Write structured log entry and emit LOG event.

        Mechanics MAY attach player, turn_number, or custom fields (e.g., phase, outcome).

        Args:
            message: Log message
            level: Log level (INFO or DEBUG)
            **extra: Additional context fields

        Example:
            >>> runtime.log("Turn started", level=LogLevel.DEBUG, player="Alice", turn=1)
            >>> runtime.log("Match truncated", level=LogLevel.INFO, max_turns=100)
        """
        # Add match context to extra
        log_extra = {
            "match_id": self._match_id,
            "session_id": self._session_id,
            "batch_id": self._batch_id,
            **extra,
        }

        # Format extra fields into message (AgentDeckLogger doesn't support extra kwarg)
        if extra:
            extra_str = ", ".join(f"{k}={v}" for k, v in extra.items())
            log_message = f"{message} ({extra_str})"
        else:
            log_message = message

        # Write to logger based on level (LogLevel only has INFO and DEBUG)
        if self._logger:
            if level == LogLevel.DEBUG:
                self._logger.debug(log_message)
            else:
                # Default to info for any other level
                self._logger.info(log_message)

        # Emit LOG event for spectators
        # Note: session_id/batch_id/match_id go in EventContext, not payload
        # Only include the extra fields from caller, not match context
        self.emit_event(
            EventType.LOG,
            message=message,
            level=level.value if hasattr(level, "value") else str(level),
            log_context=extra,  # Pass extra fields as log_context
        )

    def checkpoint(self, state: Dict[str, Any]) -> None:
        """Persist a supported complete boundary when checkpoint execution is active.

        Ordinary execution has no persistence request. Checkpoint execution must
        commit successfully before the mechanic may begin another turn.
        """
        checkpoint_session = getattr(self._console, "_checkpoint_session", None)
        if checkpoint_session is not None:
            checkpoint_session.capture(state)
