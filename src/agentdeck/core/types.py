"""
Core data types for AgentDeck v1.0.0 framework.

This module defines the foundational types used throughout AgentDeck:
- Event system types (Event, EventContext, EventType)
- Player interaction types (HandshakeResult, ActionResult)
- Game state types (GameStatus, MatchResult)
- Prompt composition types (LifecyclePhase, PromptBundle, TemplateError)
- Supporting infrastructure (TurnContext, RandomGenerator)

All types are designed for JSON serialization and replay compatibility.
"""

from __future__ import annotations

import copy
import json
import random
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Mapping, Optional, TypedDict

from ..utils.outcome import (
    has_team_result_scope,
    summarize_team_outcomes,
    team_outcomes_from_metadata,
    validate_team_outcomes,
)

# ============================================================================
# Event System Types (SPEC-OBSERVABILITY v1.0.0 §4)
# ============================================================================


class EventType(Enum):
    """
    Standardized event types for the AgentDeck event system.

    Per SPEC-OBSERVABILITY v1.0.0 §3:
    - Lifecycle events: Emitted by Console/AgentDeck
    - Structural gameplay events: Emitted by execution helpers (TurnLoop)
    - Domain events: Custom game-specific events (emitted as strings, not enum)

    Event ordering per SPEC-CONSOLE §6.6 E1:
    SESSION_START → BATCH_START → MATCH_START → PLAYER_HANDSHAKE_* →
    GAMEPLAY → PLAYER_CONCLUSION → MATCH_END → BATCH_END → SESSION_END
    """

    # Session lifecycle events (SPEC-OBSERVABILITY §3.1)
    SESSION_START = "session_start"
    SESSION_END = "session_end"

    # Batch lifecycle events (SPEC-OBSERVABILITY §3.1)
    BATCH_START = "batch_start"
    BATCH_END = "batch_end"

    # Match lifecycle events (SPEC-OBSERVABILITY §3.1)
    MATCH_START = "match_start"
    MATCH_END = "match_end"

    # Player lifecycle events (SPEC-OBSERVABILITY §3.1.1)
    PLAYER_HANDSHAKE_START = "player_handshake_start"
    PLAYER_HANDSHAKE_COMPLETE = "player_handshake_complete"
    PLAYER_HANDSHAKE_ABORT = "player_handshake_abort"
    PLAYER_ACTION_PARSE_FAILED = "player_action_parse_failed"  # v1.2.0: Parse failure event
    PLAYER_CONCLUSION = "player_conclusion"

    # Structural gameplay events (SPEC-OBSERVABILITY §3.2)
    GAMEPLAY = "gameplay"
    PHASE_RESOLVED = "phase_resolved"
    # DIALOGUE_TURN removed in schema v1.3 - prompt metadata embedded in lifecycle events

    # Console events (SPEC-MONITOR v1.0.0 §4.3)
    # Live, immediate events for system-level observation (not replayed)
    CONSOLE_BATCH_START = "console_batch_start"
    CONSOLE_BATCH_PROGRESS = "console_batch_progress"
    CONSOLE_WORKER_START = "console_worker_start"
    CONSOLE_WORKER_TURN = "console_worker_turn"
    CONSOLE_WORKER_COMPLETE = "console_worker_complete"
    CONSOLE_WORKER_FAILED = "console_worker_failed"
    CONSOLE_BATCH_COMPLETE = "console_batch_complete"

    # Logging events
    LOG = "log"


class EventContext(TypedDict, total=False):
    """
    Context metadata envelope for all events.

    Per SPEC-OBSERVABILITY v1.0.0 §4.1, this TypedDict provides structured
    metadata that accompanies every Event object routed through EventBus.

    Field guarantees (SPEC-SPECTATOR §5.5 CA1-CA3):
    - CA1: session_id MUST be present (except early construction events)
    - CA2: match_id MUST be present during match execution (MATCH_START → MATCH_END)
    - CA3: phase_index MUST be present during GAMEPLAY events; MAY be absent for
           handshake/conclusion events

    All fields are optional (total=False) to support partial context in early
    lifecycle events and legacy recordings.

    Time semantics:
    - timestamp: Wall-clock time for logging (time.time())
    - monotonic_time: Monotonic time for duration calculations (time.monotonic());
      None during replay when the recording did not retain this clock

    Phase semantics:
    - phase_index: Zero-based canonical counter (SPEC-OBSERVABILITY §4.1)
    """

    # Core correlation IDs
    session_id: Optional[str]  # Session identifier (may be None before session init)
    batch_id: str  # Batch identifier (present in BATCH_* and below)
    match_id: str  # Match identifier (present in MATCH_* and GAMEPLAY)

    # Phase progression (present in GAMEPLAY events)
    phase_index: int  # Zero-based canonical phase counter

    # Timing metadata (present in all events)
    timestamp: float  # Wall-clock time (time.time())
    monotonic_time: Optional[float]  # None when unavailable in a replay source


@dataclass
class Event:
    """
    Unified event object routed through EventBus.

    Per SPEC-OBSERVABILITY v1.0.0 §4, all spectators receive this single Event
    structure regardless of event type. This enables:
    - Consistent replay (same Event objects during live and replay)
    - Type-safe handler signatures
    - JSON serialization for recording

    Fields:
        type: Event identifier (e.g., "match_start", "bid_placed")
              - EventType enum values normalized to strings
              - Custom domain events use snake_case strings
        data: Event-specific payload (must be JSON-serializable)
        context: EventContext envelope with session/match/phase metadata
        timestamp: Event creation time (auto-populated)
        duration: Event duration in seconds (may be updated post-emission)

    Example:
        event = Event(
            type="gameplay",
            data={"player": "Alice", "action": "ATTACK"},
            context={"session_id": "s1", "match_id": "m1", "phase_index": 0},
            timestamp=time.time(),
            duration=0.1
        )
    """

    type: str
    data: Dict[str, Any]
    context: EventContext
    timestamp: float = field(default_factory=time.time)
    duration: float = 0.1


@dataclass
class SpectatorContext:
    """
    Dataclass representation of EventContext for type-safe access.

    Helper for spectators to extract context fields without dict lookups.
    Use via `Spectator.context_from(event.context)` per SPEC-SPECTATOR v1.0.0 §4.

    Example:
        def on_gameplay(self, event: Event):
            ctx = self.context_from(event.context)
            print(f"Match {ctx.match_id}, Phase {ctx.phase_index}")
    """

    session_id: Optional[str]
    batch_id: Optional[str] = None
    match_id: Optional[str] = None
    phase_index: Optional[int] = None
    timestamp: Optional[float] = None
    monotonic_time: Optional[float] = None

    @classmethod
    def from_event(cls, context: Optional[EventContext]) -> "SpectatorContext":
        """
        Convert EventContext dict to typed SpectatorContext.

        Handles missing fields gracefully (returns None for absent keys).
        Per SPEC-SPECTATOR §5.2 SS4, spectators MUST tolerate missing fields.

        Args:
            context: EventContext dict (may be None or have missing fields)

        Returns:
            SpectatorContext with all fields extracted (None for missing)
        """
        if not context:
            return cls(session_id=None)
        return cls(
            session_id=context.get("session_id"),
            batch_id=context.get("batch_id"),
            match_id=context.get("match_id"),
            phase_index=context.get("phase_index"),
            timestamp=context.get("timestamp"),
            monotonic_time=context.get("monotonic_time"),
        )


# ============================================================================
# Player Interaction Types (SPEC-PLAYER v1.5.0, SPEC-CONTROLLER v1.3.0)
# ============================================================================


@dataclass
class HandshakeContext:
    """
    Context provided to Player.build_handshake_bundle() and execute_handshake().

    Per SPEC-PLAYER v1.5.0 §6, console provides this context so players can
    tailor handshake prompts with match-specific information.

    Fields:
        match_id: Match identifier
        player_name: Name of the player being validated
        opponent_names: List of opponent names
        game_name: Game identifier
        seed: Match seed for reproducibility
        handshake_template_id: Template identifier used
        metadata: Optional additional context (game instructions, etc.)

    Example:
        context = HandshakeContext(
            match_id="match-123",
            player_name="Alice",
            opponent_names=["Bob"],
            game_name="FixedDamageGame",
            seed=42,
            handshake_template_id="default",
            metadata={"game_instructions": "Attack or use potions..."}
        )
    """

    match_id: str
    player_name: str
    opponent_names: List[str]
    game_name: str
    seed: Optional[int]
    handshake_template_id: str = "default"
    metadata: Optional[Dict[str, Any]] = None


@dataclass
class HandshakeResult:
    """
    Result from parsing handshake response (SPEC-CONTROLLER v1.0.0 §4.1).

    The handshake phase is the first of three player lifecycle phases:
    handshake → turn → conclusion. This result indicates whether the player
    acknowledged match conditions and is ready to proceed.

    Fields:
        accepted: True if player acknowledged, False if rejected
        normalized_response: Cleaned/parsed response text
        raw_response: Original Player response (for prompt metadata)
        reason: Optional explanation for acceptance/rejection
        metadata: Controller-specific parsing metadata

    Example:
        result = HandshakeResult(
            accepted=True,
            normalized_response="OK",
            raw_response="I'm ready to play! OK.",
            reason="Contains acknowledgment keyword",
            metadata={"keywords_found": ["OK", "ready"]}
        )
    """

    accepted: bool
    normalized_response: Optional[str] = None
    raw_response: str = ""
    reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class HandshakeResponse:
    """
    Raw handshake response returned by Player.execute_handshake().

    Per SPEC-PLAYER v1.5.0, this response is unvalidated. Console is
    responsible for controller validation and lifecycle events.

    Fields:
        response_text: Raw Player response
        usage_info: Optional provider usage metadata (tokens, cost, latency)
        retries: Optional retry count used by provider
        retry_durations: Optional list of backoff delays (seconds)
        attempt_durations: Optional list of attempt durations (seconds)
    """

    response_text: str
    usage_info: Optional[Dict[str, Any]] = None
    retries: Optional[int] = None
    retry_durations: Optional[List[float]] = None
    attempt_durations: Optional[List[float]] = None
    provider_call: Optional[Dict[str, Any]] = None


@dataclass
class ActionResult:
    """
    Result from parsing turn action response (SPEC-CONTROLLER v1.0.0 §4.2).

    Returned by ActionController.parse() during the turn phase of player lifecycle.
    Contains the parsed action plus optional reasoning and controller metadata.

    Fields:
        action: Parsed action string (e.g., "ATTACK", "BID:100")
        reasoning: Optional reasoning extracted by controller
        metadata: Controller-specific metadata (validation, retries, etc.)
        raw_response: Original Player response (for prompt metadata)

    Example:
        result = ActionResult(
            action="ATTACK",
            reasoning="Opponent is weak, go aggressive",
            raw_response="REASONING: Opponent is weak\nACTION: ATTACK",
            metadata={"validated": True, "allowed_actions": ["ATTACK", "DEFEND"]}
        )
    """

    action: str
    reasoning: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    raw_response: Optional[str] = None


@dataclass
class MatchContext:
    """
    Console-managed context for match execution.

    Per SPEC-PLAYER v1.5.0 §6, this extends basic match metadata with
    lifecycle tracking (handshake_completed) and RNG information.

    Per SPEC-CONSOLE §3 M4, includes previous_match_result for batch-local
    state-dependent player ordering (auction games, previous-winner-first, etc.).

    Fields:
        match_id: Match identifier
        players: List of player names
        game_name: Game identifier
        seed: Match seed for reproducibility
        handshake_completed: True after all players complete handshake
        rng_info: Optional RNG state/metadata
        previous_match_result: Previous match result within current batch (None for first match)
        conclusion_prompt: Optional override prompt for conclusion phase

    Example:
        context = MatchContext(
            match_id="match-123",
            players=["Alice", "Bob"],
            game_name="FixedDamageGame",
            seed=42,
            handshake_completed=True,
            rng_info={"seed": 42, "state": ...},
            previous_match_result=prev_result  # From previous match in batch
        )
    """

    match_id: str
    players: List[str]
    game_name: str
    seed: Optional[int]
    handshake_completed: bool = False
    rng_info: Optional[Dict[str, Any]] = None
    previous_match_result: Optional["MatchResult"] = None  # Forward reference for type hint
    conclusion_prompt: Optional[str] = None


class ActionParseError(Exception):
    """
    Structured exception raised when an action Controller cannot parse a Player response.

    Per SPEC-CONTROLLER v1.2.0 §5.7 (APF), this exception carries the originating
    ParseResult to preserve full diagnostic context (candidates, reasoning, metadata)
    for Console, Recorder, and research analysis.

    Attributes:
        parse_result: The ParseResult that triggered the failure
        message: Human-readable error description (reuses ParseResult.error)

    Example:
        try:
            action_result = parse_result.to_action_result()
        except ActionParseError as e:
            print(f"Parsing failed: {e}")
            print(f"Candidates: {e.parse_result.metadata.get('candidates')}")
    """

    def __init__(self, parse_result: "ParseResult"):
        self.parse_result = parse_result
        error_msg = parse_result.error or "Failed to parse action from Player response"
        super().__init__(f"Action parsing failed: {error_msg}")


class ProviderRequestError(RuntimeError):
    """Transport failure with explicit retry permission and preserved diagnostics."""

    def __init__(self, message: str, *, diagnostic: Dict[str, Any]) -> None:
        super().__init__(message)
        self.diagnostic = copy.deepcopy(diagnostic)
        self.retryable = diagnostic.get("retryable") is True


class ProviderResponseProjectionError(RuntimeError):
    """An SDK response entered custody but could not yield Player answer text."""

    def __init__(self, message: str, *, provider_call: Dict[str, Any], usage_info: Dict[str, Any]):
        super().__init__(message)
        self.provider_call = copy.deepcopy(provider_call)
        self.usage_info = copy.deepcopy(usage_info)


class PlayerResponseUnavailableError(RuntimeError):
    """A declared provider call exhausted its attempts without a response."""

    def __init__(
        self,
        *,
        player_name: str,
        provider: str,
        model: str,
        call_id: str,
        provider_call: Dict[str, Any],
        retries: int,
        retry_durations: List[float],
        attempt_durations: List[float],
        cause_type: str,
        cause_message: str,
    ) -> None:
        self.player_name = player_name
        self.provider = provider
        self.model = model
        self.call_id = call_id
        self.provider_call = copy.deepcopy(provider_call)
        self.retries = retries
        self.retry_durations = list(retry_durations)
        self.attempt_durations = list(attempt_durations)
        self.cause_type = cause_type
        self.cause_message = cause_message
        attempts = retries + 1
        super().__init__(
            f"No response became available from {provider}/{model} for "
            f"Player {player_name} after {attempts} attempts: {cause_message}"
        )


class MatchAbortedError(Exception):
    """
    Exception raised when match must be aborted due to parse failure with ABORT_MATCH policy.

    Per SPEC-CONSOLE v0.5.0 §6.11 PF4, this exception signals that the match should terminate
    but Console MUST still emit MATCH_END and record the partial match before propagating.

    Attributes:
        player_name: Name of player who caused abort
        parse_error: Original ActionParseError with ParseResult
        turn_context: Turn context when failure occurred
        policy: The ParseFailurePolicy that was applied (always ABORT_MATCH)

    Usage:
        Raised by Console.get_player_action() when game policy returns ABORT_MATCH.
        Caller (Console._play_match or _MatchWorker) catches this, emits MATCH_END with
        metadata["outcome"] = "aborted", then terminates execution.
    """

    def __init__(
        self,
        player_name: str,
        parse_error: "ActionParseError",
        turn_context: Optional["TurnContext"],
        policy: "ParseFailurePolicy",
    ):
        self.player_name = player_name
        self.parse_error = parse_error
        self.turn_context = turn_context
        self.policy = policy
        self.abort_state: Optional[Dict[str, Any]] = None

        # Tolerate None turn_context (for reconstructed exceptions)
        if turn_context is not None:
            turn_info = f"at turn {turn_context.turn_number}"
        else:
            turn_info = "(turn context unavailable)"

        super().__init__(f"Match aborted due to parse failure: {player_name} {turn_info}")


class MatchForfeitedError(Exception):
    """
    Exception raised when match ends due to parse failure with FORFEIT policy.

    Similar to MatchAbortedError, but the failing player loses (other players win).
    Console MUST emit MATCH_END with winner set before propagating.

    Attributes:
        player_name: Name of player who forfeited
        parse_error: Original ActionParseError with ParseResult
        turn_context: Turn context when failure occurred
        policy: The ParseFailurePolicy that was applied (always FORFEIT)
        winner: Name of the winning player (opponent of forfeiter)

    Usage:
        Raised by Console.get_player_action() when game policy returns FORFEIT.
        Caller emits MATCH_END with metadata["outcome"] = "forfeit" and winner set.
    """

    def __init__(
        self,
        player_name: str,
        parse_error: "ActionParseError",
        turn_context: Optional["TurnContext"],
        policy: "ParseFailurePolicy",
        winner: str,
    ):
        self.player_name = player_name
        self.parse_error = parse_error
        self.turn_context = turn_context
        self.policy = policy
        self.winner = winner
        self.forfeit_state: Optional[Dict[str, Any]] = None

        # Tolerate None turn_context (for reconstructed exceptions)
        if turn_context is not None:
            turn_info = f"at turn {turn_context.turn_number}"
        else:
            turn_info = "(turn context unavailable)"

        super().__init__(f"Match forfeited: {player_name} {turn_info}, winner: {winner}")


@dataclass
class ParseResult:
    """
    Structured parsing outcome returned by action controllers.

    Per SPEC-CONTROLLER v1.2.0 §4, action controllers return ParseResult to enable
    stateless parsing. Callers convert to ActionResult via to_action_result() method.

    This two-step pattern (parse → convert) separates parsing logic from error handling,
    allowing controllers to be pure functions. Parsing failures raise ActionParseError
    to ensure they surface for evaluation rather than being hidden by fallback mechanisms.
    """

    success: bool
    action: Optional[str]
    raw_response: str
    reasoning: Optional[str] = None
    error: Optional[str] = None
    normalized_action: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    prompt_text: Optional[str] = None
    prompt_blocks: List[Dict[str, Any]] = field(default_factory=list)
    renderer_output: Dict[str, Any] = field(default_factory=dict)
    controller_format: Optional[str] = None
    usage_info: Optional[Dict[str, Any]] = None
    provider_call: Optional[Dict[str, Any]] = None
    retries: Optional[int] = None
    retry_durations: List[float] = field(default_factory=list)
    attempt_durations: List[float] = field(default_factory=list)
    prompt_composition: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        if self.normalized_action is not None and not isinstance(self.normalized_action, str):
            raise TypeError(
                "ParseResult.normalized_action must be str or None; use metadata= for action data"
            )
        if not isinstance(self.metadata, dict):
            raise TypeError("ParseResult.metadata must be a dict; use named optional arguments")

    def to_action_result(self) -> ActionResult:
        """
        Convert the parse result into an ActionResult.

        Per SPEC-CONTROLLER v1.2.0 §5.4 (VF2-VF4), this method raises ActionParseError
        when success=False instead of applying fallback semantics. This ensures parsing
        failures surface explicitly for research evaluation.

        Returns:
            ActionResult with parsed action and metadata

        Raises:
            ActionParseError: If parsing failed (success=False). The exception exposes
                             the originating ParseResult via error.parse_result.

        Example:
            parse_result = controller.parse(raw_response)
            try:
                action_result = parse_result.to_action_result()
            except ActionParseError as e:
                # Console handles failure via _handle_parse_failure()
                logger.error(f"Parse failed: {e.parse_result.error}")
        """
        if not self.success:
            raise ActionParseError(self)

        if not self.action:
            # Mark as failure before raising so ParseResult in exception is truthful
            self.success = False
            self.error = self.error or "Action parsing succeeded but no action was extracted"
            raise ActionParseError(self)

        metadata = dict(self.metadata)
        metadata.setdefault("parser_success", True)

        result = ActionResult(
            action=self.action,
            reasoning=self.reasoning,
            metadata=metadata,
            raw_response=self.raw_response,
        )
        return result


# ============================================================================
# Game State Types (SPEC-GAME v0.6.0)
# ============================================================================


class ParseFailurePolicy(Enum):
    """
    Policy outcomes for action parsing failures.

    Per SPEC-GAME v0.6.0 §4, games return one of these values from
    on_action_parse_failure() to instruct Console how to handle the failure.

    Values:
        FORFEIT: Failing player loses immediately (default behavior)
        SKIP_TURN: Consume the failing player's turn and continue match
        ABORT_MATCH: Terminate match immediately
        RETRY_ONCE: Console re-issues prompt exactly once (deterministic)

    Example:
        def on_action_parse_failure(self, player_name, error, turn_context):
            # Custom game policy: give one retry, then forfeit
            if turn_context.turn_number == 1:
                return ParseFailurePolicy.RETRY_ONCE
            return ParseFailurePolicy.FORFEIT
    """

    ABORT_MATCH = "abort"  # Terminate match immediately
    SKIP_TURN = "skip"  # Consume the failing player's turn, continue match
    FORFEIT = "forfeit"  # Failing player loses immediately (default)
    RETRY_ONCE = "retry"  # Console re-issues prompt exactly once


@dataclass
class GameStatus:
    """
    Game state status returned by Game.status().

    Per SPEC-GAME v1.0.0 §3.4, games return this to indicate whether the
    match is complete and who won (if applicable).

    Fields:
        is_over: True if match is complete
        winner: Winner's name (or None for draw/ongoing)
        team_outcomes: Explicit terminal classifications, separate from individual results

    Example:
        status = GameStatus(is_over=True, winner="Alice")
    """

    is_over: bool
    winner: Optional[str] = None
    team_outcomes: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        """Reject ambiguous or nonterminal team classifications at declaration."""
        self.team_outcomes = validate_team_outcomes(
            self.team_outcomes, winner=self.winner, is_over=self.is_over
        )


@dataclass
class MatchResult:
    """
    Complete result from a single match execution.

    Returned by Console.run() and stored in recordings. Contains final state,
    event stream, seed for reproducibility, and metadata.

    Fields:
        winner: Winner's name (or None for draw)
        final_state: Final game state dict
        events: Complete event stream (for replay)
        seed: Match seed used (for reproducibility)
        metadata: Additional match metadata (players, dialogue, duration, etc.)
        team_outcomes: Derived copy of metadata['team_outcomes'], when declared

    Example:
        result = MatchResult(
            winner="Alice",
            final_state={"health": {"Alice": 20, "Bob": 0}},
            events=[...],
            seed=42,
            metadata={
                "players": ["Alice", "Bob"],
                "match_id": "match-123",
                "dialogue": [...]
            }
        )
    """

    winner: Optional[str]
    final_state: Dict[str, Any]
    events: List[Event]
    seed: Optional[int]
    metadata: Dict[str, Any]

    @property
    def team_outcomes(self) -> Dict[str, str]:
        """Copy the Game's scoped classification from its canonical metadata."""
        return team_outcomes_from_metadata(self.metadata, winner=self.winner)


@dataclass
class MatchArtifact:
    """
    Artifacts from a worker match execution (SPEC-PARALLEL v1.0.0 §4).

    Used internally by Console for parallel execution. Workers capture events
    in an isolated EventBus, then return artifacts for main-thread replay.

    This type enables the event replay pattern that preserves spectator and
    recorder behavior: workers execute matches in parallel on isolated copies,
    then the main thread replays their events in match_index order.

    Fields:
        match_index: Original match index in batch (for ordering results)
        result: MatchResult with final state, winner, metadata
        events: Captured events from worker's isolated EventBus

    Note:
        - match_index ensures deterministic ordering even if matches complete
          out-of-order in parallel execution
        - events include full context (session_id, batch_id, match_id) for replay
        - This type is internal; users never see it (they receive MatchResults)

    Example:
        # Worker returns artifact after isolated execution
        artifact = MatchArtifact(
            match_index=2,
            result=MatchResult(...),
            events=[Event(...), Event(...), ...]
        )

        # Console replays events in order
        for artifact in sorted(artifacts, key=lambda a: a.match_index):
            console._replay_events(artifact.replay_events)
    """

    match_index: int
    result: MatchResult
    events: List[Event]  # Sanitized snapshots for result.events (Player->name conversion)
    replay_events: List[tuple[EventType, Dict[str, Any], Dict[str, Any]]] = field(
        default_factory=list
    )  # Original payloads for spectator replay


@dataclass
class MatchResults:
    """
    Container for multiple match results with analysis helpers.

    Returned by AgentDeck.play() when running multiple matches. Provides
    convenience methods for win rate analysis and summary statistics.

    Example:
        results = deck.play(game, players, matches=10)
        print(results.summary)
        rate = results.win_rates['Alice']
        print("Alice win rate unavailable" if rate is None else f"Alice win rate: {rate:.1%}")
    """

    matches: List[MatchResult]
    recording_health: Dict[str, Any] = field(default_factory=dict)

    def __len__(self) -> int:
        """Number of matches."""
        return len(self.matches)

    def __getitem__(self, index: int) -> MatchResult:
        """Access match by index."""
        return self.matches[index]

    @property
    def single(self) -> MatchResult:
        """
        Convenience accessor for single match.

        Raises:
            ValueError: If not exactly one match in results
        """
        if len(self.matches) != 1:
            raise ValueError(f"Expected 1 match, got {len(self.matches)}")
        return self.matches[0]

    @property
    def win_rates(self) -> Dict[str, Optional[float]]:
        """
        Calculate win rates for each player.

        Returns:
            Player to rate (0.0-1.0), or None without eligible completed games.
        """
        from .outcomes import statistics

        return {
            name: value["win_rate"]
            for name, value in statistics(self.matches)["players"].items()
            if value["individual_slots"]
        }

    @property
    def summary(self) -> str:
        """
        Generate human-readable summary.

        Returns:
            Multi-line string with match count and win rates
        """
        from .outcomes import statistics

        stats = statistics(self.matches)
        lines = [
            f"Matches played: {len(self.matches)} (resolved slots); completed games: {stats['completed_games']}"
        ]
        for player, row in stats["players"].items():
            if not row["individual_slots"]:
                continue
            rate = "unavailable" if row["win_rate"] is None else f"{row['win_rate']:.1%}"
            lines.append(
                f"{player}: {row['wins']}/{row['individual_matches']} ({rate}); outcomes: {row['outcomes']}"
            )
        for team_id, outcomes in summarize_team_outcomes(self.matches).items():
            counts = ", ".join(f"{outcome}: {count}" for outcome, count in outcomes.items())
            lines.append(f"Team {team_id}: {counts}")
        unclassified_teams = sum(
            has_team_result_scope(match) and not match.team_outcomes for match in self.matches
        )
        if unclassified_teams:
            lines.append(f"Team Matches without a declared outcome: {unclassified_teams}")

        return "\n".join(lines)


# ============================================================================
# Supporting Types
# ============================================================================


def _immutable_mutation(*args, **kwargs):
    raise TypeError("Prompt context snapshots are immutable")


class _FrozenDict(dict):
    """Private JSON-compatible snapshot used only at prompt boundaries."""

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = (
        _immutable_mutation
    )

    def __deepcopy__(self, memo):
        return self

    def __reduce__(self):
        return type(self), (dict(self),)


class _FrozenList(list):
    __setitem__ = __delitem__ = append = clear = extend = insert = pop = remove = reverse = sort = (
        __iadd__
    ) = __imul__ = _immutable_mutation

    def __deepcopy__(self, memo):
        return self

    def __reduce__(self):
        return type(self), (list(self),)


def _freeze_prompt_value(value):
    if isinstance(value, Mapping):
        return _FrozenDict({key: _freeze_prompt_value(item) for key, item in value.items()})
    if isinstance(value, list):
        return _FrozenList(_freeze_prompt_value(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze_prompt_value(item) for item in value)
    return copy.deepcopy(value)


@dataclass(frozen=True)
class RenderResult:
    """
    Immutable renderer output containing text and metadata (SPEC-RENDERER v0.3.0 §4).

    frozen=True ensures immutability so recorder hashes remain stable.
    This is critical for replay integrity and observability.

    Fields:
        text: Primary rendered output passed to PromptBuilder
        metadata: JSON-serializable dict (sections, format hints, token estimates)

    Example:
        result = RenderResult(
            text="=== Game State ===\nHealth: 100\n...",
            metadata={"format": "text", "sections": ["header", "health"]}
        )

    Note: Cannot modify fields after creation due to frozen=True. Create new
          instance instead of mutating.
    """

    text: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        metadata = {} if self.metadata is None else self.metadata
        if not isinstance(metadata, dict):
            raise TypeError("RenderResult.metadata must be a JSON-serializable dict")
        # Validate before the Player is called, and preserve the public JSON-native
        # snapshot contract (including tuple/list and object-key normalisation).
        snapshot = json.loads(json.dumps(metadata, allow_nan=False))
        object.__setattr__(self, "metadata", _freeze_prompt_value(snapshot))


# ============================================================================
# Prompt Composition Types (SPEC-PROMPT-BUILDER v0.4.0)
# ============================================================================


class LifecyclePhase(Enum):
    """
    Player lifecycle phases for prompt composition.

    Per SPEC-PROMPT-BUILDER v0.4.0 §6 and SPEC-PLAYER v1.0.0 §3:
    - HANDSHAKE: Initial acknowledgment phase (player accepts match conditions)
    - TURN: Repeated action selection phase (player chooses action each turn)
    - CONCLUSION: Final reflection phase (player receives match outcome)

    Example:
        bundle = builder.compose(
            phase=LifecyclePhase.TURN,
            render_result=...,
            controller_format=...
        )
    """

    HANDSHAKE = "handshake"
    TURN = "turn"
    CONCLUSION = "conclusion"


@dataclass(frozen=True)
class PromptContext:
    """
    Immutable context passed to custom providers during prompt composition.

    Per SPEC-PROMPT-BUILDER v0.4.0 §6 PS1, this context is frozen to prevent
    providers from mutating state mid-composition. Nested JSON metadata and extras are snapshotted during construction;
    providers cannot mutate the executing turn context.

    Fields:
        phase: Lifecycle phase (HANDSHAKE/TURN/CONCLUSION)
        turn_number: 1-based turn counter (0 for handshake/conclusion)
        render_result: Renderer output (game view text + metadata)
        controller_format: Action controller format instructions
        handshake_controller_format: Handshake controller format instructions
        turn_context: Optional turn execution metadata
        extras: Additional researcher-provided data (immutable JSON snapshot)

    Example:
        def hint_provider(ctx: PromptContext) -> str:
            if ctx.turn_number > 5:
                return "Consider defensive strategy"
            return ""

    Note: Cannot modify fields after creation due to frozen=True. The extras
          field and its nested JSON containers are read-only snapshots.
    """

    phase: LifecyclePhase
    turn_number: int
    render_result: RenderResult
    controller_format: str
    handshake_controller_format: Optional[str]
    turn_context: Optional[TurnContext]
    extras: Mapping[str, Any]

    def __post_init__(self):
        object.__setattr__(self, "extras", _freeze_prompt_value(self.extras))
        if self.turn_context is not None:
            snapshot = object.__new__(_FrozenTurnContext)
            snapshot.__dict__.update(copy.deepcopy(self.turn_context.__dict__))
            object.__setattr__(self, "turn_context", snapshot)


@dataclass
class PromptBlock:
    """
    Single content block rendered into a prompt.

    Per SPEC-PROMPT-BUILDER v0.4.0 §6, blocks capture which placeholders
    were substituted during composition for observability and debugging.

    Fields:
        key: Placeholder name (e.g., "game_view", "strategy")
        content: Rendered content for this block
        metadata: Optional block-specific metadata (from renderer, etc.)

    Example:
        block = PromptBlock(
            key="game_view",
            content="Health: 100\n...",
            metadata={"sections": ["header", "health"]}
        )
    """

    key: str
    content: str
    metadata: Optional[Dict[str, Any]] = None


@dataclass
class PromptBundle:
    """
    Complete prompt composition result with metadata.

    Per SPEC-PROMPT-BUILDER v0.4.0 §6, PromptBuilder.compose() returns this
    bundle containing both the Player-facing text and metadata for
    recorder/debugging.

    Fields:
        text: Final rendered Player-facing prompt string
        blocks: Ordered list of blocks rendered (observability)
        metadata: Required bundle metadata (template_id, phase, turn_number, blocks_rendered)

    Required metadata keys (SPEC-PROMPT-BUILDER §5.3 MC1):
        - template_id: Identifier for the template used (str)
        - phase: Lifecycle phase (str, e.g., "turn")
        - turn_number: Turn number (int, 0 for handshake/conclusion)
        - blocks_rendered: List of block keys rendered (e.g., ["game_view", "controller_format"])

    Example:
        bundle = builder.compose(phase=LifecyclePhase.TURN, ...)
        prompt_text = bundle.text  # Present to the Player's response source
        template_used = bundle.metadata["template_id"]
        blocks_included = bundle.metadata["blocks_rendered"]
    """

    text: str
    blocks: List[PromptBlock]
    metadata: Dict[str, Any] = field(default_factory=dict)


class TemplateError(Exception):
    """
    Raised when template rendering fails.

    Per SPEC-PROMPT-BUILDER v0.4.0 §6, template errors include context
    for debugging (placeholder name, template ID, phase).

    Common causes:
        - Undefined placeholder (not in auto-bound sources, extras, or custom providers)
        - Provider exception during evaluation
        - Invalid template syntax

    Example:
        try:
            bundle = builder.compose(...)
        except TemplateError as e:
            print(f"Template error: {e}")
            print(f"Placeholder: {e.placeholder}")
            print(f"Template: {e.template_id}")
            print(f"Phase: {e.phase}")
    """

    def __init__(
        self,
        message: str,
        placeholder: Optional[str] = None,
        template_id: Optional[str] = None,
        phase: Optional[str] = None,
    ):
        """
        Initialize template error with context.

        Args:
            message: Human-readable error description
            placeholder: Placeholder name that triggered error (if applicable)
            template_id: Template identifier (if applicable)
            phase: Lifecycle phase (if applicable)
        """
        self.placeholder = placeholder
        self.template_id = template_id
        self.phase = phase
        super().__init__(message)


# ============================================================================
# Legacy Types (Backward Compatibility)
# ============================================================================


@dataclass
class PromptBlockMetadata:
    """
    Lightweight serialization schema for prompt sections.

    NOTE: Legacy type for backward compatibility. Will be removed when
    PromptBuilder is rewritten per SPEC-PROMPT-BUILDER v1.0.0.
    """

    key: str
    content: str

    def to_dict(self) -> Dict[str, Any]:
        stripped = self.content.strip()
        return {
            "key": self.key,
            "content": stripped,
            "length": len(stripped),
        }


@dataclass
class ActionMetadata:
    """
    Structured metadata captured for each player action.

    NOTE: Legacy type for backward compatibility. Will be removed when
    Player is rewritten per SPEC-PLAYER v1.0.0.
    """

    raw_prompt: str
    prompt_blocks: List[PromptBlockMetadata]
    prompt_length: int
    raw_response: Optional[str] = None
    usage_info: Optional[Dict[str, Any]] = None
    retries: int = 0
    retry_durations: List[float] = field(default_factory=list)
    attempt_durations: List[float] = field(default_factory=list)
    turn_context: Optional[Dict[str, Any]] = None
    extras: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to JSON-serializable dictionary for action metadata."""
        payload: Dict[str, Any] = {
            "raw_prompt": self.raw_prompt,
            "prompt_length": self.prompt_length,
            "prompt_blocks": [block.to_dict() for block in self.prompt_blocks],
            "retries": self.retries,
            "retry_durations": list(self.retry_durations),
            "attempt_durations": list(self.attempt_durations),
        }
        if self.raw_response is not None:
            payload["raw_response"] = self.raw_response
        if self.usage_info is not None:
            payload["usage_info"] = self.usage_info
        if self.turn_context is not None:
            payload["turn_context"] = self.turn_context
        if self.extras:
            payload["extras"] = dict(self.extras)
        return payload


@dataclass
class TurnContext:
    """
    Metadata describing a single turn execution.

    Passed to Player.decide() and ActionController.parse() to provide
    turn-specific context beyond the game state.

    Fields:
        match_id: Match identifier
        turn_number: 1-based counter (human-friendly)
        turn_index: 0-based phase index (internal constructor name retained)
        player: Current player's name
        started_at: Turn start timestamp
        duration: Turn duration in seconds
        rng_seed: Optional RNG seed for this turn
        rng_label: Optional RNG label for debugging
        decision_id: Optional stable simultaneous decision-slot identity

    Example:
        ctx = TurnContext(
            match_id="match-123",
            turn_number=5,
            turn_index=4,
            player="Alice",
            started_at=time.time(),
            duration=1.2,
            rng_seed=12345
        )
    """

    match_id: str
    turn_number: int  # 1-based counter for display
    turn_index: int  # 0-based phase index
    player: str
    started_at: float
    duration: float
    rng_seed: Optional[int] = None
    rng_label: Optional[str] = None
    decision_id: Optional[str] = None

    @property
    def phase_index(self) -> int:
        """Canonical zero-based phase index."""
        return self.turn_index

    def to_dict(self) -> Dict[str, Any]:
        """
        Convert to JSON-serializable dictionary.

        Use for:
        - Recording turn data for replay
        - Embedding in ActionResult.metadata
        - Emitting in events to spectators

        Returns:
            Dictionary with all turn context fields (omits None values)
        """
        payload = {
            "match_id": self.match_id,
            "turn_number": self.turn_number,
            "phase_index": self.phase_index,
            "player": self.player,
            "started_at": self.started_at,
            "duration": self.duration,
            "ended_at": self.started_at + self.duration,
        }
        if self.rng_seed is not None:
            payload["rng_seed"] = self.rng_seed
        if self.rng_label:
            payload["rng_label"] = self.rng_label
        if self.decision_id is not None:
            payload["decision_id"] = self.decision_id
        return payload


class _FrozenTurnContext(TurnContext):
    """Provider-facing copy; the executing mechanic retains its mutable context."""

    __setattr__ = __delattr__ = _immutable_mutation

    def __deepcopy__(self, memo):
        return self


class RandomGenerator:
    """
    Encapsulates random number generation for reproducibility.

    Per SPEC.md §2.4, AgentDeck ensures full reproducibility through
    deterministic seeding. Each game instance receives its own RNG to
    ensure reproducible results independent of global random state.

    Example:
        rng = RandomGenerator(seed=42)
        first_player = rng.choice(["Alice", "Bob"])
        damage = rng.randint(10, 20)
    """

    def __init__(self, seed: Optional[int] = None):
        """
        Initialize with optional seed for reproducibility.

        Args:
            seed: Optional integer seed (None for non-deterministic)
        """
        self._rng = random.Random(seed)
        self.seed = seed

    def randint(self, a: int, b: int) -> int:
        """Return random integer in range [a, b], inclusive."""
        return self._rng.randint(a, b)

    def random(self) -> float:
        """Return random float in range [0.0, 1.0)."""
        return self._rng.random()

    def choice(self, seq):
        """Return random element from non-empty sequence."""
        return self._rng.choice(seq)

    def shuffle(self, seq):
        """Shuffle sequence in-place."""
        self._rng.shuffle(seq)

    def sample(self, population, k):
        """Return k unique random elements from population."""
        return self._rng.sample(population, k)

    def uniform(self, a: float, b: float) -> float:
        """Return random float N such that a <= N <= b."""
        return self._rng.uniform(a, b)

    def gauss(self, mu: float, sigma: float) -> float:
        """Return random float from Gaussian distribution."""
        return self._rng.gauss(mu, sigma)

    def getstate(self):
        """Return internal state for later restoration."""
        return self._rng.getstate()

    def setstate(self, state):
        """Restore internal state from previous getstate()."""
        self._rng.setstate(state)

    def fork(self, salt: Any = None) -> "RandomGenerator":
        """
        Create a new RNG with a derived seed.

        Useful for creating independent RNGs for sub-components while
        maintaining reproducibility from the parent seed.

        Behavior:
        - Seeded parent: Derives deterministic seed from parent seed + salt
        - Unseeded parent: Derives seed from parent's current RNG state

        Args:
            salt: Optional salt for seed derivation

        Returns:
            New RandomGenerator with derived seed
        """
        import hashlib

        if self.seed is not None:
            # Seeded parent: derive deterministic seed from parent seed + salt
            combined = f"{self.seed}:{salt}".encode()
            hash_bytes = hashlib.sha256(combined).digest()
            # Use first 8 bytes as new seed (max 64-bit int)
            new_seed = int.from_bytes(hash_bytes[:8], "big") % (2**32)
        else:
            # Unseeded parent: derive from current RNG state
            new_seed = self._rng.getrandbits(64) % (2**32)

        return RandomGenerator(new_seed)


# ============================================================================
# Logging Types
# ============================================================================


class LogLevel(Enum):
    """
    Logging levels for AgentDeck framework.

    Simplified to two levels per AGENTS.md philosophy:
    - INFO: Match narrative (turns, actions, reasoning, state changes)
    - DEBUG: System diagnostics (API calls, tokens, retries, errors)
    """

    INFO = "info"
    DEBUG = "debug"


# ============================================================================
# Legacy Types (Backward Compatibility)
# ============================================================================

ReplaySpeed = Callable[[float, float], float]
"""Legacy type for replay speed functions. Will be removed in future versions."""
