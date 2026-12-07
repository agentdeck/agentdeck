"""
Turn-based game mechanic implementation.

Implements the canonical contract per:
- SPEC-GAME-MECHANIC-TURN-BASED v2.0.0 §4 (Public API)
- SPEC-GAME-MECHANIC-TURN-BASED v2.0.0 §5 (Invariants TL1-TL6)

Key components:
- TurnResult: Dataclass returned by game.run()
- TurnBasedGame: Base class for sequential turn games
- TurnLoop: Helper that executes deterministic turns using MatchRuntime

Critical invariants:
- TL1: Deterministic Setup - reuse runtime.initial_state or fork RNG before game.setup()
- TL2: Single Acting Player - get_current_player must return valid player
- TL3: Runtime Usage - MUST use runtime for all infrastructure
- TL4: Prompt/Response Capture - every decide() → record_turn()
- TL5: Error Propagation - annotate exceptions with context
- TL6: Replay Fidelity - attach phase_index/turn_number to events
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from ..base.game import Game
from ..event_factory import EventFactory
from ..game_event_emitter import GameEventEmitter
from ..state_adapter import StateAdapter
from ..types import ActionResult, Event, TurnContext

if TYPE_CHECKING:
    from ..base.player import Player
    from ..match_runtime import MatchRuntime
    from ..types import MatchContext
    from ..types import RandomGenerator


@dataclass
class TurnResult:
    """
    Solid return type used by TurnBasedGame.run().

    Lives in agentdeck.core.mechanics.turn_based per SPEC-GAME-MECHANIC-TURN-BASED.

    Attributes:
        final_state: JSON-serializable game state dict
        events: List of gameplay events emitted during match
        truncated_by_max_turns: True if match ended due to turn limit

    Example:
        >>> result = TurnResult(
        ...     final_state={"winner": "Alice", "health": {"Alice": 100, "Bob": 0}},
        ...     events=[...],
        ...     truncated_by_max_turns=False,
        ... )
    """

    final_state: Dict[str, Any]
    events: List[Event]
    truncated_by_max_turns: bool = False


class TurnBasedGame(Game):
    """
    Default base class for sequential turn games.

    Provides run() implementation that delegates to TurnLoop helper. Game authors
    SHOULD inherit from this class and MUST NOT override run() unless implementing
    a brand-new sequential mechanic.

    Hooks available for customization:
        - get_current_player(state, players, *, rng, match_context) → str
          Override for asymmetric turn order or dynamic scheduling
        - on_turn_start(turn_context) → None
          Optional hook invoked before each turn (default no-op)
        - on_turn_end(turn_context, mechanic_events) → None
          Optional hook invoked after each turn (default no-op)
        - on_action_parse_failure(...) → ParseFailurePolicy
          Defined in Game base class, used by runtime

    Example:
        >>> class MyGame(TurnBasedGame):
        ...     instructions = "Choose WAIT."
        ...     allowed_actions = ["WAIT"]
        ...     default_handshake_template = "{game_instructions}\\n{handshake_controller_format}"
        ...
        ...     def setup(self, players, seed):
        ...         return {"health": {p: 100 for p in players}, "seed": seed}
        ...
        ...     def update(self, state, player, action, *, rng):
        ...         # Apply action
        ...         return state
        ...
        ...     def status(self, state):
        ...         # Check win condition
        ...         return GameStatus(...)
        ...
        ...     def get_view(self, state, player):
        ...         return state

    See SPEC-GAME-MECHANIC-TURN-BASED.md §4.1 for complete contract.
    """

    @property
    def mechanic(self) -> str:
        """Canonical provenance slug for the stock sequential mechanic."""
        return "turn_based"

    def run(
        self,
        runtime: MatchRuntime,
        players: List[Player],
    ) -> TurnResult:
        """
        Execute the turn-based mechanic using TurnLoop helper.

        This default implementation delegates to TurnLoop which handles:
        - Setup phase with RNG fork
        - Turn-by-turn execution with state management
        - Event emission via runtime
        - Parse failure handling via runtime
        - Validation via runtime

        Args:
            runtime: Per-match infrastructure context (created by Console)
            players: Ordered list of Player instances

        Returns:
            TurnResult with final_state, events, truncated_by_max_turns

        Note:
            Game authors MUST NOT override this method unless implementing a
            fundamentally new sequential mechanic. Use hooks (get_current_player,
            on_turn_start, on_turn_end) for customization.

        Example:
            >>> # Console creates runtime and calls game.run()
            >>> runtime = MatchRuntime(console=console, game=game, ...)
            >>> result = game.run(runtime, players)
            >>> assert isinstance(result, TurnResult)
            >>> assert result.final_state["winner"] in [p.name for p in players]
        """
        return TurnLoop(self, runtime, players).run()

    def get_current_player(
        self,
        state: Dict[str, Any],
        player_names: List[str],
        *,
        rng: RandomGenerator,
        match_context: MatchRuntime,
    ) -> str:
        """
        Return acting player name for the next turn (defaults to round-robin).

        Override for custom turn order logic (auction bidding, phase-based rotation,
        dynamic initiatives).

        Args:
            state: Current canonical game state
            player_names: Ordered list of player names
            rng: Mechanic RNG fork (for deterministic tie-breaking)
            match_context: Match context (match_id, previous results, etc.)

        Returns:
            Player name who should act next (MUST be from player_names list)

        Raises:
            ValueError: If returned name not in player_names (TurnLoop validates)

        Default Implementation:
            Round-robin: players[(first_player_idx + turn_number - 1) % len(players)]

        Override Examples:
            - Auction: return state["next_bidder"]
            - Phase-based: return state["phase_leader"] if state["phase"] == "bidding" else ...
            - State-dependent: Use rng to break ties deterministically

        See SPEC-GAME.md §4 get_current_player for complete contract.
        """
        # Default round-robin implementation
        turn_number = state.get("_turn_count", 1)
        first_player_idx = state.get("_first_player_idx", 0)
        current_idx = (first_player_idx + turn_number - 1) % len(player_names)
        return player_names[current_idx]

    def on_turn_start(self, turn_context: TurnContext) -> None:
        """
        Optional hook invoked before each turn (default no-op).

        Games MAY override to perform custom logic before turn execution
        (e.g., phase transitions, resource generation, event triggers).

        Args:
            turn_context: Immutable turn metadata (turn_number, player, timestamps, etc.)

        Example:
            >>> def on_turn_start(self, turn_context):
            ...     if turn_context.turn_number % 5 == 0:
            ...         self.emit_event("resource_generation", player=turn_context.player_name)
        """
        pass  # Default no-op

    def on_turn_end(
        self,
        turn_context: TurnContext,
        mechanic_events: List[Event],
    ) -> None:
        """
        Optional hook invoked after each turn (default no-op).

        Games MAY override to perform custom logic after turn execution
        (e.g., end-of-turn effects, cleanup, state transitions).

        Args:
            turn_context: Immutable turn metadata
            mechanic_events: Events emitted during this turn

        Example:
            >>> def on_turn_end(self, turn_context, mechanic_events):
            ...     # Trigger end-of-turn damage
            ...     if turn_context.turn_number > 10:
            ...         self.emit_event("poison_damage", player=turn_context.player_name)
        """
        pass  # Default no-op


class TurnLoop:
    """
    Execute the canonical turn-based game flow using MatchRuntime.

    This helper is used by TurnBasedGame.run() to execute sequential turns.
    It uses MatchRuntime as the exclusive gateway for all infrastructure
    interactions (events, recorder, RNG, parse failures, validation, logging).

    Example usage (from TurnBasedGame.run):
        >>> from .mechanics.turn_based import TurnLoop, TurnResult
        >>> def run(self, runtime, players):
        ...     return TurnLoop(self, runtime, players).run()

    See SPEC-GAME-MECHANIC-TURN-BASED.md §4.2 for complete contract.
    """

    # Mechanic-owned bookkeeping keys that must survive each turn.
    # If game.update() returns a fresh dict that drops these, TurnLoop
    # re-injects them from the pre-turn snapshot and logs a one-time
    # per-match warning. See SPEC-GAME-MECHANIC-TURN-BASED §5.
    _MECHANIC_KEYS = ("_turn_count", "_first_player_idx")

    def __init__(
        self,
        game: TurnBasedGame,
        runtime: MatchRuntime,
        players: List[Player],
    ) -> None:
        """
        Initialize TurnLoop with game, runtime, and players.

        Args:
            game: Game instance (provides setup, update, status, get_view, get_current_player)
            runtime: MatchRuntime instance (provides infrastructure: events, recorder, RNG, etc.)
            players: Ordered list of Player instances

        Note:
            TurnLoop uses runtime as exclusive gateway per TL3 invariant.
        """
        self.game = game
        self.runtime = runtime
        self.players = players
        self.player_names = [p.name for p in players]
        self.event_factory = EventFactory(runtime.match_id)
        self._mechanic_keys_warned: set = set()

    def run(self) -> TurnResult:
        """
        Execute turn-based game flow with MatchRuntime infrastructure.

        Steps (per SPEC-GAME-MECHANIC-TURN-BASED §4.2):
            1. Reuse runtime.initial_state or fork RNG and call game.setup(..., seed=...) (TL1)
            2. Validate initial state via runtime
            3. Select first player and emit event
            4. Loop until game.status().is_over or max_turns:
                a. Get current player via game.get_current_player()
                b. Build TurnContext
                c. Get player view and call player.decide()
                d. Apply action via game.update()
                e. Record turn via runtime
                f. Emit custom events from game.get_events()
                g. Validate state via runtime
                h. Check game status
            5. Return TurnResult

        Returns:
            TurnResult with (final_state, events, truncated_by_max_turns)

        Invariants Enforced:
            - TL1: Fork RNG before setup
            - TL2: Validate get_current_player returns valid player
            - TL3: Use runtime for all infrastructure
            - TL4: Record every turn via runtime.record_turn()
            - TL5: Annotate exceptions with match_context
            - TL6: Attach phase_index/turn_number to events
        """
        from ..types import MatchForfeitedError

        # Make factory and emitter available for custom game hooks.
        # Each match owns its own game instance during normal AgentDeck execution:
        # sequential runs reuse one game object serially, and parallel workers deep-copy
        # the game before invoking the mechanic. These bindings are therefore scoped to
        # a single in-flight match.
        emitter = GameEventEmitter(
            self.runtime._console.event_bus,  # Access via runtime's console
            self.runtime.match_id,
            dispatch=self.runtime.emit_event,
        )
        previous_factory = self.game.event_factory
        previous_emitter = self.game.event_emitter
        self.game.bind_event_factory(self.event_factory)
        self.game.bind_event_emitter(emitter)

        state: Dict[str, Any] = {}
        try:
            initial_state = self.runtime.initial_state
            if initial_state is None:
                # TL1: Deterministic Setup - fork RNG before game.setup()
                setup_rng = self.runtime.fork_rng("setup")
                assert setup_rng.seed is not None
                try:
                    state = self.game.setup(self.player_names, seed=setup_rng.seed)
                except Exception as e:
                    self._annotate_error(e, turn_number=0, player="unknown")
                    raise

                # Type check: setup() must return a dict
                if not isinstance(state, dict):
                    raise TypeError(
                        f"{self.game.__class__.__name__}.setup() must return a dict, "
                        f"got {type(state).__name__}. "
                        f"turn_number=0, player_name=unknown, "
                        f"match_id={self.runtime.match_id}"
                    )

            else:
                state = copy.deepcopy(initial_state)
            state.setdefault("_turn_count", 1)
            events: List[Event] = []

            # Validate initial state via runtime (TL3)
            self.runtime.validate_state(state)

            # Select first player (emits event via runtime)
            self._select_first_player(state)

            # Main turn loop
            truncated = False
            while state["_turn_count"] <= self.runtime.max_turns:
                # Check if game is over
                try:
                    status = self.game.status(state)
                except Exception as e:
                    turn_num = state.get("_turn_count", "unknown")
                    # TL5: Include match_id in exception messages
                    self._annotate_error(e, turn_number=turn_num, player="unknown")
                    raise

                if status.is_over:
                    break

                # Execute turn and collect events
                turn_state = self._execute_turn(state)
                state = turn_state.final_state
                events.extend(turn_state.events)
                self.runtime.checkpoint(state)
            else:
                # Loop exited because we hit max_turns (not via break)
                truncated = True
                if state["_turn_count"] > self.runtime.max_turns:
                    state["_turn_count"] = self.runtime.max_turns

            return TurnResult(
                final_state=state,
                events=events,
                truncated_by_max_turns=truncated,
            )
        except MatchForfeitedError as forfeit_error:
            # Allow game to enrich terminal state before Console emits MATCH_END
            forfeit_state = getattr(forfeit_error, "forfeit_state", copy.deepcopy(state))
            updated_state = self.game.on_match_forfeited(
                forfeit_state,
                forfeit_error.player_name,
                forfeit_error.parse_error,
                forfeit_error.policy,
            )
            forfeit_error.forfeit_state = updated_state
            raise
        except Exception as error:
            if not hasattr(error, "match_context"):
                self._annotate_error(
                    error,
                    turn_number=(state or {}).get("_turn_count", 0),
                    player=getattr(self, "_active_player", "unknown"),
                )
            raise
        finally:
            # TL6: Restore bindings even if mechanics raise (MR6)
            self.game.bind_event_factory(previous_factory)
            self.game.bind_event_emitter(previous_emitter)
            emitter.clear_phase_index()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _select_first_player(self, state: Dict[str, Any]) -> None:
        """
        Select first player using RNG fork and emit event via runtime.

        Updates state with _first_player_idx for round-robin sequencing.
        Emits FIRST_PLAYER_SELECTED event via runtime.
        """
        first_idx = state.get("_first_player_idx")
        if not isinstance(first_idx, int) or not 0 <= first_idx < len(self.players):
            # Fork RNG for first player selection (TL1)
            first_player_rng = self.runtime.fork_rng("first_player_selection")
            first_idx = first_player_rng.randint(0, len(self.players) - 1)
        state["_first_player_idx"] = first_idx

        # Store in console for metadata (accessed via runtime's console reference)
        self.runtime._console.first_player_info = {
            "name": self.players[first_idx].name,
            "index": first_idx,
        }

        # Log via runtime (TL3)
        from ..types import LogLevel

        self.runtime.log(
            f"First player selected: {self.players[first_idx].name} (index {first_idx})",
            level=LogLevel.DEBUG,
        )

    def _execute_turn(self, state: Dict[str, Any]) -> TurnResult:
        """
        Execute a single turn using runtime infrastructure.

        Steps:
            1. Get current player via game.get_current_player() with RNG
            2. Build TurnContext
            3. Get player view and call player.decide()
            4. Apply action via game.update() with RNG fork
            5. Record turn via runtime.record_turn() (sole GAMEPLAY emission path)
            6. Emit custom game events via runtime
            7. Validate state via runtime
            8. Check status and increment turn counter

        Returns:
            TurnResult with (final_state, events, truncated=False)
        """
        adapter = StateAdapter(state)

        turn_number = adapter.before.get("_turn_count", 1)
        turn_index = turn_number - 1

        # Fork RNG for this turn (TL1, TL3)
        turn_rng = self.runtime.fork_rng(f"turn_{turn_number}")

        # TL2: Get current player and validate
        current_player_name = self.game.get_current_player(
            state,
            self.player_names,
            rng=turn_rng,
            match_context=self.runtime,
        )

        self._active_player = current_player_name

        # Set phase index for event emitter
        if self.game.event_emitter is not None:
            self.game.event_emitter.set_phase_index(turn_index)

        # Find player object (TL2: validate player name)
        player_obj = None
        for p in self.players:
            if p.name == current_player_name:
                player_obj = p
                break

        if player_obj is None:
            # TL2: Raise ValueError for invalid player (not RuntimeError)
            raise ValueError(
                f"Game {self.game.__class__.__name__}.get_current_player() returned "
                f"'{current_player_name}' which is not in the player list: {self.player_names}. "
                f"turn_number={turn_number}, player_name={current_player_name}, "
                f"match_id={self.runtime.match_id}"
            )

        turn_start = time.time()

        # Get player view (pass copy to prevent get_view from mutating snapshot)
        state_copy_for_view = copy.deepcopy(adapter.before)
        try:
            player_view = self.game.get_view(state_copy_for_view, current_player_name)
        except Exception as e:
            # TL5: Include match_id in exception messages
            self._annotate_error(e, turn_number=turn_number, player=current_player_name)
            raise

        # Build TurnContext (TL6)
        turn_rng_label = f"turn-{turn_number}-{current_player_name}"
        turn_ctx = TurnContext(
            match_id=self.runtime.match_id,
            turn_number=turn_number,
            turn_index=turn_index,
            player=current_player_name,
            started_at=turn_start,
            duration=0.0,
            rng_seed=turn_rng.seed,
            rng_label=turn_rng_label,
        )

        self.game.on_turn_start(turn_ctx)

        from ..interaction import resolve_turn_interaction

        interaction = resolve_turn_interaction(self.game, player_obj, player_view, turn_ctx)
        interaction_kwargs = {"interaction": interaction} if interaction is not None else {}

        # Get player action (via console helper - maintains existing interface)
        # NOTE (TL3): Ideally this would go through runtime.get_player_action() instead
        # of runtime._console.get_player_action(). Currently the console method handles
        # parse failures internally with retries/abort/forfeit logic. A future refactor
        # could expose this via runtime to maintain the runtime-gateway contract.
        # Wrap in try/except to capture state before abort/forfeit (PF4)
        from ..types import MatchAbortedError, MatchForfeitedError

        try:
            action = self.runtime._console.get_player_action(
                player_view,
                player_obj,
                self.game,
                turn_context=turn_ctx,
                **interaction_kwargs,
            )
        except (MatchAbortedError, MatchForfeitedError) as e:
            # Copy current state into error before re-raising (PF4 compliance)
            # This ensures Console can emit MATCH_END with real final_state
            if isinstance(e, MatchAbortedError):
                e.abort_state = copy.deepcopy(state)
            else:  # MatchForfeitedError
                e.forfeit_state = copy.deepcopy(state)
            raise

        # Apply action via game.update with RNG fork
        skipped = bool((action.metadata or {}).get("_skip_turn"))
        try:
            updated_state = (
                adapter.working
                if skipped
                else self._apply_action(adapter, current_player_name, action, turn_rng)
            )
            final_state = adapter.commit(updated_state)
        except (Exception, KeyboardInterrupt) as error:
            # The response was acquired successfully even though its transition
            # could not be committed. Preserve that evidence without publishing
            # a partially mutated working state as a successful transition.
            self._annotate_error(error, turn_number=turn_number, player=current_player_name)
            turn_ctx.duration = time.time() - turn_start
            action.metadata = dict(action.metadata or {})
            action.metadata["application_error"] = {
                "type": type(error).__name__,
                "message": str(error),
                "committed": False,
                "state_snapshot": "last_committed",
            }
            action.metadata["turn_context"] = turn_ctx.to_dict()
            self.runtime.record_turn(
                player=current_player_name,
                state_before=adapter.before,
                state_after=adapter.before,
                action=action,
                turn_context=turn_ctx,
            )
            raise

        # Defensively restore mechanic-owned bookkeeping keys if game.update()
        # returned a fresh dict that dropped them. Authors should preserve these
        # per SPEC-GAME-MECHANIC-TURN-BASED §5; this fail-soft prevents a KeyError
        # on the next turn's get_current_player() / turn-count advance.
        self._restore_mechanic_keys(adapter.before, final_state)

        # Update turn context duration
        turn_duration = time.time() - turn_start
        turn_ctx.duration = turn_duration

        # Log turn via console logger (maintains existing interface)
        if self.runtime._console.logger:
            self.runtime._console.logger.turn(
                turn_number=turn_number,
                player=current_player_name,
                action=action.action,
                reasoning=action.reasoning,
                state_before=adapter.before,
                state_after=final_state,
                duration=turn_duration,
                usage_info=action.metadata.get("usage_info") if action.metadata else None,
            )

        # Attach turn context to action metadata
        action.metadata = action.metadata or {}
        action.metadata["turn_context"] = turn_ctx.to_dict()

        # TL4: Record turn via runtime - emit GAMEPLAY event with PM1-PM6 metadata
        # Per SPEC-GAME-MECHANIC-TURN-BASED v2.0.0 TL4 and SPEC-MATCH-RUNTIME §4.3,
        # runtime.record_turn() automatically extracts PM metadata from ActionResult
        # (raw_response, controller metadata, usage_info) and emits complete GAMEPLAY event.
        self.runtime.record_turn(
            player=current_player_name,
            state_before=adapter.before,
            state_after=final_state,
            action=action,
            turn_context=turn_ctx,
        )

        # Get custom events from game (TL6)
        custom_events = (
            [] if skipped else self.game.get_events(adapter.before, current_player_name, action)
        )
        turn_events: List[Event] = []
        if custom_events:
            # TL6: Validate JSON-serializability of custom events
            import json

            for event in custom_events:
                try:
                    json.dumps(event.data)
                except (TypeError, ValueError) as e:
                    raise TypeError(
                        f"Custom event '{event.type}' has non-JSON-serializable data: {e}. "
                        f"match_id={self.runtime.match_id}, turn={turn_number}"
                    ) from e
            turn_events.extend(custom_events)

        # Emit custom events via runtime (TL3)
        for event in custom_events or []:
            event_payload = dict(event.data)
            event_payload.setdefault("phase_index", turn_index)
            event_payload.setdefault("match_id", self.runtime.match_id)
            self.runtime.emit_event(event.type, **event_payload)

        # Check game status
        try:
            status = self.game.status(final_state)
        except Exception as e:
            # TL5: Include match_id in exception messages
            self._annotate_error(e, turn_number=turn_number, player=current_player_name)
            raise

        # Increment turn counter if game not over
        if not status.is_over:
            next_turn_count = adapter.before.get("_turn_count", 1) + 1
            current_turn_count = final_state.get("_turn_count")
            if not isinstance(current_turn_count, int) or current_turn_count < next_turn_count:
                final_state["_turn_count"] = next_turn_count

        self.game.on_turn_end(turn_ctx, turn_events)

        # Clear phase index
        if self.game.event_emitter is not None:
            self.game.event_emitter.clear_phase_index()

        return TurnResult(final_state=final_state, events=turn_events)

    def _annotate_error(self, error: BaseException, *, turn_number: Any, player: str) -> None:
        """Attach execution context without replacing the original domain exception."""
        context = {
            "turn_number": turn_number,
            "player_name": player,
            "match_id": self.runtime.match_id,
        }
        if getattr(error, "match_context", None) == context:
            return
        setattr(error, "match_context", context)
        if hasattr(error, "add_note"):
            error.add_note(", ".join(f"{key}={value}" for key, value in context.items()))

    def _restore_mechanic_keys(
        self,
        before: Dict[str, Any],
        after: Dict[str, Any],
    ) -> None:
        """
        Re-inject mechanic-owned bookkeeping keys if update() dropped them.

        Games returning a fresh dict from update() MUST preserve _turn_count
        and _first_player_idx per SPEC-GAME-MECHANIC-TURN-BASED §5. When an
        author forgets, TurnLoop copies the keys from the pre-turn snapshot
        and logs a one-time per-match warning naming the responsible game
        class. This keeps matches from crashing with a KeyError on the next
        turn while still nudging the author to fix their update().
        """
        console_logger = getattr(self.runtime._console, "logger", None)
        for key in self._MECHANIC_KEYS:
            if key in after:
                continue
            if key not in before:
                continue
            after[key] = copy.deepcopy(before[key])
            if key in self._mechanic_keys_warned:
                continue
            self._mechanic_keys_warned.add(key)
            if console_logger is not None:
                console_logger.warning(
                    f"{self.game.__class__.__name__}.update() dropped mechanic "
                    f"key {key!r}; TurnLoop re-injected it from the pre-turn "
                    f"snapshot. Preserve mechanic keys by starting with "
                    f"`state = dict(game_state)` "
                    f"(see SPEC-GAME-MECHANIC-TURN-BASED §5). "
                    f"match_id={self.runtime.match_id}"
                )

    def _apply_action(
        self,
        adapter: StateAdapter,
        player: str,
        action: ActionResult,
        turn_rng,
    ) -> Optional[Dict[str, Any]]:
        """
        Apply action via game.update() and validate state via runtime.

        Args:
            adapter: StateAdapter tracking before/working/after states
            player: Acting player name
            action: Parsed action result
            turn_rng: Deterministic RNG fork for this turn

        Returns:
            Updated state dict (or None if game mutated in-place)

        Raises:
            RuntimeError: If game.update() fails
            TypeError: If game.update() returns wrong type
            ValueError: If game.validate_state() fails
        """
        turn_num = adapter.before.get("_turn_count", "unknown")

        # Call game.update() with error context
        try:
            updated_state = self.game.update(
                adapter.working,
                player,
                action,
                rng=turn_rng,
            )
        except Exception as e:
            self._annotate_error(e, turn_number=turn_num, player=player)
            raise

        # Type check: update() must return dict or None (in-place mutation)
        if updated_state is not None and not isinstance(updated_state, dict):
            raise TypeError(
                f"{self.game.__class__.__name__}.update() must return a dict or None, "
                f"got {type(updated_state).__name__}. "
                f"turn_number={turn_num}, player_name={player}, "
                f"match_id={self.runtime.match_id}"
            )

        # TL3: Validate state via runtime
        state_to_validate = updated_state if updated_state is not None else adapter.working
        try:
            self.runtime.validate_state(state_to_validate)
        except Exception as e:
            self._annotate_error(e, turn_number=turn_num, player=player)
            raise

        return updated_state


__all__ = ["TurnResult", "TurnBasedGame", "TurnLoop"]
