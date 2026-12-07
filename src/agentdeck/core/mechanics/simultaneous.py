"""Logical simultaneous decisions, per SPEC-GAME-MECHANIC-SIMULTANEOUS v0.1.0."""

from __future__ import annotations

import copy
import json
import time
from abc import abstractmethod
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from ..base.game import Game
from ..event_factory import EventFactory
from ..game_event_emitter import GameEventEmitter
from ..types import (
    ActionParseError,
    ActionResult,
    MatchAbortedError,
    MatchForfeitedError,
    ParseFailurePolicy,
    RandomGenerator,
    TurnContext,
)
from .turn_based import TurnResult

if TYPE_CHECKING:
    from ..base.player import Player
    from ..match_runtime import MatchRuntime


class SimultaneousGame(Game):
    """Collect filtered decisions from a shared snapshot, then resolve them together.

    Implement ``resolve_actions`` instead of the single-actor ``update`` hook.
    Player calls may execute sequentially; no current-phase decision is exposed
    to another Player through its view or conversation.
    """

    @property
    def mechanic(self) -> str:
        """Canonical provenance slug for the stock simultaneous mechanic."""
        return "simultaneous"

    def run(self, runtime: MatchRuntime, players: List[Player]) -> TurnResult:
        return SimultaneousLoop(self, runtime, players).run()

    def get_phase_players(
        self,
        state: Dict[str, Any],
        player_names: List[str],
        *,
        rng: RandomGenerator,
        match_context: MatchRuntime,
    ) -> List[str]:
        """Select a nonempty, unique participant subset in collection order."""
        return list(player_names)

    @abstractmethod
    def resolve_actions(
        self,
        state: Dict[str, Any],
        actions: Dict[str, Optional[ActionResult]],
        *,
        rng: RandomGenerator,
    ) -> Optional[Dict[str, Any]]:
        """Resolve the complete set; ``None`` actions represent explicit policy skips."""

    def update(self, game_state, player, action, *, rng):
        """This mechanic has no single-actor update operation."""
        raise NotImplementedError("SimultaneousGame uses resolve_actions(), not update()")

    def on_action_parse_failure(
        self,
        player_name: str,
        error: ActionParseError,
        turn_context: TurnContext,
    ) -> ParseFailurePolicy:
        """Abort safely for any roster size unless the Game chooses another policy."""
        return ParseFailurePolicy.ABORT_MATCH


class SimultaneousLoop:
    """Execute repeated or individually composed simultaneous phases.

    Reuse one instance throughout a match so ``run_phase`` owns phase numbering
    and the shared phase budget. A custom Game can pass a resolver callable and
    mix one-Player and many-Player phases with ordinary Python control flow.
    """

    def __init__(self, game: Game, runtime: MatchRuntime, players: List[Player]) -> None:
        self.game = game
        self.runtime = runtime
        self.players = list(players)
        self.player_names = [player.name for player in self.players]
        if (
            not self.player_names
            or any(not isinstance(name, str) or not name for name in self.player_names)
            or len(self.player_names) != len(set(self.player_names))
        ):
            raise ValueError(
                "SimultaneousLoop requires a nonempty roster with unique Player names; "
                f"match_id={runtime.match_id}"
            )
        self._players_by_name = dict(zip(self.player_names, self.players))
        self._roster_indexes = {name: index for index, name in enumerate(self.player_names)}
        self._phase_index = 0
        # Library-owned provenance; public callers read runtime.mechanic.
        self.runtime._mechanic = "simultaneous"

    def run(self) -> TurnResult:
        """Reuse setup/handshake state and repeat phases until terminal or limited."""
        event_start = len(self.runtime.events)
        state: Dict[str, Any] = {}
        try:
            initial_state = self.runtime.initial_state
            if initial_state is None:
                setup_seed = self.runtime.fork_rng("setup").seed
                assert setup_seed is not None
                state = self.game.setup(list(self.player_names), seed=setup_seed)
            else:
                state = copy.deepcopy(initial_state)
            self._validate_state(state)
            while not self.game.status(copy.deepcopy(state)).is_over:
                result = self.run_phase(state)
                state = result.final_state
                if result.truncated_by_max_turns:
                    return TurnResult(state, self._events_since(event_start), True)
            return TurnResult(state, self._events_since(event_start))
        except (Exception, KeyboardInterrupt) as error:
            if not hasattr(error, "committed_state"):
                self._annotate_error(error, state, self._phase_index, None)
            raise

    def run_phase(
        self,
        state: Dict[str, Any],
        participants: Optional[List[str]] = None,
        *,
        resolve: Optional[Callable[..., Optional[Dict[str, Any]]]] = None,
    ) -> TurnResult:
        """Collect all slots before a single validated, observable joint transition."""
        phase_index = self._phase_index
        event_start = len(self.runtime.events)
        committed = copy.deepcopy(state)
        active_player = None

        try:
            self._validate_state(committed)
            if self.game.status(copy.deepcopy(committed)).is_over:
                return TurnResult(committed, [])
            if phase_index >= self.runtime.max_turns:
                return TurnResult(committed, [], True)
            self._phase_index += 1
            resolver = (
                resolve if resolve is not None else getattr(self.game, "resolve_actions", None)
            )
            if not callable(resolver):
                raise TypeError("Simultaneous phase requires a callable resolve_actions or resolve")

            with self._game_events(phase_index):
                if participants is None:
                    selector = getattr(self.game, "get_phase_players", None)
                    participants = (
                        selector(
                            copy.deepcopy(committed),
                            list(self.player_names),
                            rng=self.runtime.fork_rng(
                                f"simultaneous/phase/{phase_index}/participants"
                            ),
                            match_context=self.runtime,
                        )
                        if callable(selector)
                        else list(self.player_names)
                    )
                participants = self._validate_participants(participants)

                # Complete every filtered view before the first response is requested.
                views = {}
                for name in participants:
                    active_player = name
                    view = self.game.get_view(copy.deepcopy(committed), name)
                    views[name] = copy.deepcopy(view)

                actions: Dict[str, Optional[ActionResult]] = {}
                decision_ids = []
                skipped_players = []
                for name in participants:
                    active_player = name
                    roster_index = self._roster_indexes[name]
                    rng_label = f"simultaneous/phase/{phase_index}/decision/{roster_index}"
                    decision_rng = self.runtime.fork_rng(rng_label)
                    identity = f"{self.runtime.match_id}/phase/{phase_index}/player/{roster_index}"
                    started_at = time.time()
                    context = TurnContext(
                        match_id=self.runtime.match_id,
                        turn_number=phase_index + 1,
                        turn_index=phase_index,
                        player=name,
                        started_at=started_at,
                        duration=0.0,
                        rng_seed=decision_rng.seed,
                        rng_label=rng_label,
                        decision_id=identity,
                    )
                    action = copy.deepcopy(
                        self.runtime.get_player_action(
                            copy.deepcopy(views[name]),
                            self._players_by_name[name],
                            turn_context=context,
                        )
                    )
                    context.duration = time.time() - started_at
                    self.runtime.record_decision(
                        player=name,
                        state=committed,
                        action=action,
                        turn_context=context,
                        decision_id=identity,
                    )
                    decision_ids.append(identity)
                    skipped = bool((action.metadata or {}).get("_skip_turn"))
                    actions[name] = None if skipped else action
                    if skipped:
                        skipped_players.append(name)

                active_player = None
                resolution_label = f"simultaneous/phase/{phase_index}/resolve"
                working = copy.deepcopy(committed)
                resolved = resolver(
                    working,
                    actions,
                    rng=self.runtime.fork_rng(resolution_label),
                )
                candidate = working if resolved is None else resolved
                self._validate_state(candidate)
                candidate = copy.deepcopy(candidate)
                try:
                    self.runtime.record_phase_resolution(
                        phase_index=phase_index,
                        participants=participants,
                        decision_ids=decision_ids,
                        skipped_players=skipped_players,
                        state_before=committed,
                        state_after=candidate,
                        rng_label=resolution_label,
                    )
                finally:
                    # A callback may interrupt after the validated transition
                    # commits but before publication returns to this helper.
                    if phase_index in self.runtime._resolved_phases:
                        assert self.runtime._last_committed_state is not None
                        committed = copy.deepcopy(self.runtime._last_committed_state)
                truncated = (
                    self._phase_index >= self.runtime.max_turns
                    and not self.game.status(copy.deepcopy(committed)).is_over
                )
                return TurnResult(committed, self._events_since(event_start), truncated)
        except MatchForfeitedError as error:
            self._annotate_error(error, committed, phase_index, active_player)
            error.forfeit_state = copy.deepcopy(committed)
            try:
                if len(self.players) != 2:
                    raise ValueError("Simultaneous FORFEIT requires exactly two match Players")
                with self._game_events(phase_index):
                    error.forfeit_state = self.game.on_match_forfeited(
                        error.forfeit_state, error.player_name, error.parse_error, error.policy
                    )
            except (Exception, KeyboardInterrupt) as hook_error:
                self._annotate_error(hook_error, committed, phase_index, active_player)
                raise
            raise
        except (Exception, KeyboardInterrupt) as error:
            self._annotate_error(error, committed, phase_index, active_player)
            if isinstance(error, MatchAbortedError):
                error.abort_state = copy.deepcopy(committed)
            raise

    def _validate_participants(self, participants: List[str]) -> List[str]:
        if not isinstance(participants, list):
            raise TypeError("Simultaneous participants must be a list of Player names")
        if not participants:
            raise ValueError("Simultaneous participants must not be empty")
        seen = set()
        for name in participants:
            if not isinstance(name, str) or name not in self._players_by_name:
                raise ValueError(f"Unknown simultaneous participant: {name!r}")
            if name in seen:
                raise ValueError(f"Duplicate simultaneous participant: {name!r}")
            seen.add(name)
        return list(participants)

    def _validate_state(self, state: Dict[str, Any]) -> None:
        if not isinstance(state, dict):
            raise TypeError(f"Simultaneous state must be a dict, got {type(state).__name__}")
        json.dumps(state, allow_nan=False)
        self.runtime.validate_state(state)
        json.dumps(state, allow_nan=False)

    @contextmanager
    def _game_events(self, phase_index: int):
        factory = EventFactory(self.runtime.match_id)
        emitter = GameEventEmitter(None, self.runtime.match_id, dispatch=self.runtime.emit_event)
        previous_factory = self.game.event_factory
        previous_emitter = self.game.event_emitter
        emitter.set_phase_index(phase_index)
        try:
            self.game.bind_event_factory(factory)
            self.game.bind_event_emitter(emitter)
            yield
        finally:
            self.game.bind_event_factory(previous_factory)
            self.game.bind_event_emitter(previous_emitter)
            emitter.clear_phase_index()

    def _events_since(self, event_start: int):
        return copy.deepcopy(self.runtime.events[event_start:])

    def _annotate_error(
        self,
        error: BaseException,
        state: Dict[str, Any],
        phase_index: int,
        player: Optional[str],
    ) -> None:
        context = {
            "match_id": self.runtime.match_id,
            "phase_index": phase_index,
            "turn_number": phase_index + 1,
            "player_name": player,
        }
        setattr(error, "committed_state", copy.deepcopy(state))
        setattr(error, "match_context", context)
        if hasattr(error, "add_note"):
            error.add_note(", ".join(f"{key}={value}" for key, value in context.items()))
