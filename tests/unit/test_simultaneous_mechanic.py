"""Behavioral guarantees for the public simultaneous phase helper."""

from __future__ import annotations

import copy
import json

import pytest

from agentdeck import (
    ActionResult,
    Game,
    GameStatus,
    MatchRuntime,
    SimultaneousGame,
    SimultaneousLoop,
    TurnResult,
)
from agentdeck.core.event_bus import EventBus
from agentdeck.core.types import (
    ActionParseError,
    MatchAbortedError,
    MatchForfeitedError,
    ParseFailurePolicy,
    ParseResult,
    RandomGenerator,
)


class ChoiceGame(SimultaneousGame):
    instructions = "Choose A or B."
    allowed_actions = ["A", "B"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def __init__(self, rounds=2):
        super().__init__()
        self.rounds = rounds
        self.views = []
        self.resolutions = []
        self.setup_calls = []

    def setup(self, players, seed):
        self.setup_calls.append((players, seed))
        return {"round": 0, "choices": {}, "secrets": {name: [name] for name in players}}

    def get_view(self, state, player):
        self.views.append((player, copy.deepcopy(state)))
        return {"round": state["round"], "own_secret": state["secrets"][player]}

    def resolve_actions(self, state, actions, *, rng):
        self.resolutions.append(list(actions))
        state["round"] += 1
        state["choices"] = {
            player: action.action if action is not None else None
            for player, action in actions.items()
        }
        state["draw"] = rng.randint(0, 10_000)
        self.emit_event("choices_collected", count=len(actions))

    def status(self, state):
        return GameStatus(is_over=state["round"] >= self.rounds)

    def validate_state(self, state):
        if state["round"] < 0:
            raise ValueError("round must remain nonnegative")


class ScriptedPlayer:
    def __init__(self, name, callback=None):
        self.name = name
        self.callback = callback
        self.calls = []

    def decide(self, view, *, turn_context, extras=None):
        self.calls.append((copy.deepcopy(view), copy.deepcopy(turn_context)))
        if self.callback is not None:
            action = self.callback(view, turn_context)
            if action is not None:
                return action
        return ActionResult(
            action="A",
            raw_response="ACTION: A",
            metadata={
                "raw_prompt": json.dumps(self.calls[-1][0]),
                "controller_metadata": {"ok": True},
            },
        )


class DirectBroker:
    def __init__(self):
        self.event_bus = EventBus(session_id="session-test")
        self.event_bus.update_context(match_id="match-test", batch_id="batch-test")
        self._current_phase_index = None

    def get_player_action(self, view, player, game, *, turn_context, extras=None):
        return player.decide(view, turn_context=turn_context, extras=extras)

    def _dispatch_event(self, event_type, *, events=None, **data):
        event = self.event_bus.emit(event_type, **copy.deepcopy(data))
        if events is not None:
            events.append(event)


def make_runtime(game, *, max_turns=10, initial_state=None):
    return MatchRuntime(
        console=DirectBroker(),
        game=game,
        match_id="match-test",
        session_id="session-test",
        batch_id="batch-test",
        seed=42,
        max_turns=max_turns,
        recorder=None,
        logger=None,
        rng=RandomGenerator(42),
        initial_state=initial_state,
    )


def decisions(runtime):
    return [event for event in runtime.events if event.type == "gameplay"]


def resolutions(runtime):
    return [event for event in runtime.events if event.type == "phase_resolved"]


def test_public_game_needs_no_single_actor_update_and_defaults_to_abort():
    game = ChoiceGame()
    assert isinstance(game, Game)
    assert game.on_action_parse_failure("A", None, None) is ParseFailurePolicy.ABORT_MATCH
    with pytest.raises(NotImplementedError, match="resolve_actions"):
        game.update({}, "A", ActionResult(action="A"), rng=RandomGenerator(1))


def test_all_views_and_decisions_precede_each_joint_resolution():
    game = ChoiceGame()
    runtime = make_runtime(game)

    def inspect_view(view, context):
        assert len(game.views) == (context.phase_index + 1) * 3
        assert len(decisions(runtime)) == context.phase_index * 3 + ["A", "B", "C"].index(
            context.player
        )

    players = [ScriptedPlayer(name, inspect_view) for name in ["A", "B", "C"]]
    original_resolver = game.resolve_actions

    def inspect_resolution(state, actions, *, rng):
        assert len(decisions(runtime)) == (state["round"] + 1) * 3
        assert list(actions) == ["A", "B", "C"]
        return original_resolver(state, actions, rng=rng)

    game.resolve_actions = inspect_resolution
    result = game.run(runtime, players)
    assert isinstance(result, TurnResult)
    assert result.final_state["round"] == 2
    assert runtime.mechanic == "simultaneous"
    assert len(game.setup_calls) == 1
    assert len(decisions(runtime)) == 6
    assert len(resolutions(runtime)) == 2
    assert result.events == runtime.events
    assert not result.truncated_by_max_turns
    for index, event in enumerate(decisions(runtime)):
        assert event.data["state_before"] == event.data["state_after"]
        assert event.data["state_before"]["round"] == index // 3
        assert event.data["step_kind"] == "decision"
        assert event.data["decision_status"] == "accepted"
        assert event.data["turn_context"]["decision_id"] == event.data["decision_id"]
    for phase, event in enumerate(resolutions(runtime)):
        assert event.context["phase_index"] == phase
        assert event.data["state_after"]["round"] == phase + 1
        assert event.data["decision_ids"] == [
            decision.data["decision_id"]
            for decision in decisions(runtime)[phase * 3 : phase * 3 + 3]
        ]
        assert not {"player", "action", "interaction", "usage_info"} & event.data.keys()


def test_views_are_independent_and_hide_other_players_secrets():
    game = ChoiceGame(rounds=1)
    runtime = make_runtime(game)

    def mutate(view, context):
        view["own_secret"].append("mutation")
        view["collected_action"] = "B"

    players = [ScriptedPlayer("A", mutate), ScriptedPlayer("B")]
    result = game.run(runtime, players)
    assert players[1].calls[0][0] == {"round": 0, "own_secret": ["B"]}
    assert result.final_state["secrets"] == {"A": ["A"], "B": ["B"]}
    assert "A" not in players[1].calls[0][0]["own_secret"]


def test_view_mutation_and_shared_view_return_do_not_leak_between_players():
    game = ChoiceGame(rounds=1)
    shared_view = {}

    def view(state, player):
        assert state["round"] == 0
        state["round"] = 50
        shared_view.clear()
        shared_view["player"] = player
        return shared_view

    game.get_view = view
    players = [ScriptedPlayer("A"), ScriptedPlayer("B")]
    result = game.run(make_runtime(game), players)
    assert [player.calls[0][0] for player in players] == [{"player": "A"}, {"player": "B"}]
    assert result.final_state["round"] == 1


def test_returned_decisions_are_isolated_from_later_player_mutation():
    game = ChoiceGame(rounds=1)
    runtime = make_runtime(game)
    shared_action = ActionResult(action="A")

    def first(view, context):
        return shared_action

    def second(view, context):
        shared_action.action = "B"
        return shared_action

    result = game.run(runtime, [ScriptedPlayer("A", first), ScriptedPlayer("B", second)])
    assert result.final_state["choices"] == {"A": "A", "B": "B"}
    assert [event.data["action"]["value"] for event in decisions(runtime)] == ["A", "B"]


def test_view_failure_prevents_every_player_call_and_restores_bindings():
    game = ChoiceGame()
    previous_factory, previous_emitter = object(), object()
    game.event_factory, game.event_emitter = previous_factory, previous_emitter

    def view(state, player):
        if player == "B":
            raise LookupError("view unavailable")
        return {}

    game.get_view = view
    runtime = make_runtime(game)
    players = [ScriptedPlayer("A"), ScriptedPlayer("B")]
    with pytest.raises(LookupError, match="view unavailable") as caught:
        game.run(runtime, players)
    assert not any(player.calls for player in players)
    assert not runtime.events
    assert caught.value.match_context["player_name"] == "B"
    assert caught.value.committed_state["round"] == 0
    assert game.event_factory is previous_factory
    assert game.event_emitter is previous_emitter


@pytest.mark.parametrize("failure", [RuntimeError, KeyboardInterrupt])
def test_later_player_failure_retains_the_first_exact_decision(failure):
    game = ChoiceGame()
    runtime = make_runtime(game)

    def fail(view, context):
        raise failure("reader stopped")

    players = [ScriptedPlayer("A"), ScriptedPlayer("B", fail), ScriptedPlayer("C")]
    with pytest.raises(failure, match="reader stopped") as caught:
        game.run(runtime, players)
    assert len(decisions(runtime)) == 1
    assert decisions(runtime)[0].data["interaction"]["response_text"] == "ACTION: A"
    assert json.loads(decisions(runtime)[0].data["interaction"]["prompt_text"])["own_secret"] == [
        "A"
    ]
    assert not players[2].calls
    assert not game.resolutions
    assert not resolutions(runtime)
    assert caught.value.committed_state["round"] == 0
    assert caught.value.match_context == {
        "match_id": "match-test",
        "phase_index": 0,
        "turn_number": 1,
        "player_name": "B",
    }


@pytest.mark.parametrize("failure", ["raise", "type", "json", "validate"])
def test_rejected_resolution_preserves_decisions_and_last_committed_state(failure):
    game = ChoiceGame()
    runtime = make_runtime(game)

    def resolve(state, actions, *, rng):
        state["round"] = 99
        if failure == "raise":
            raise ArithmeticError("joint failure")
        if failure == "type":
            return [state]
        if failure == "json":
            state["not_json"] = float("nan")
        if failure == "validate":
            state["round"] = -1

    game.resolve_actions = resolve
    players = [ScriptedPlayer("A"), ScriptedPlayer("B")]
    with pytest.raises((ArithmeticError, TypeError, ValueError)) as caught:
        game.run(runtime, players)
    assert len(decisions(runtime)) == 2
    assert not resolutions(runtime)
    assert caught.value.committed_state["round"] == 0
    assert all(event.data["state_after"]["round"] == 0 for event in decisions(runtime))


def test_later_phase_failure_preserves_preceding_joint_commit():
    game = ChoiceGame(rounds=3)
    runtime = make_runtime(game)

    def fail_second_phase(view, context):
        if context.phase_index == 1:
            raise OSError("second-phase failure")

    players = [ScriptedPlayer("A"), ScriptedPlayer("B", fail_second_phase)]
    with pytest.raises(OSError) as caught:
        game.run(runtime, players)
    assert caught.value.committed_state["round"] == 1
    assert len(decisions(runtime)) == 3
    assert len(resolutions(runtime)) == 1


def test_resolution_publication_interrupt_preserves_the_observed_commit():
    game = ChoiceGame(rounds=2)
    runtime = make_runtime(game)
    observed = []

    class Interrupt:
        def on_phase_resolved(self, event):
            observed.append(event)
            assert runtime._last_committed_state["round"] == 1
            raise KeyboardInterrupt("publication interrupted")

    runtime._console.event_bus.subscribe(Interrupt())
    with pytest.raises(KeyboardInterrupt, match="publication interrupted") as caught:
        game.run(runtime, [ScriptedPlayer("A"), ScriptedPlayer("B")])

    assert observed[0].data["state_after"]["round"] == 1
    assert caught.value.committed_state == runtime._last_committed_state
    assert caught.value.committed_state["round"] == 1
    assert caught.value.match_context["phase_index"] == 0
    assert game.event_factory is None
    assert game.event_emitter is None


def test_resolution_reference_rejection_still_retains_the_prior_state():
    game = ChoiceGame(rounds=2)
    runtime = make_runtime(game)
    original_record = runtime.record_phase_resolution

    def reject_reference(**kwargs):
        kwargs["decision_ids"] = ["not-recorded"] * len(kwargs["participants"])
        original_record(**kwargs)

    runtime.record_phase_resolution = reject_reference
    with pytest.raises(ValueError) as caught:
        game.run(runtime, [ScriptedPlayer("A"), ScriptedPlayer("B")])

    assert caught.value.committed_state["round"] == 0
    assert runtime._last_committed_state is None
    assert len(decisions(runtime)) == 2
    assert not resolutions(runtime)


@pytest.mark.parametrize("rounds,truncated", [(1, False), (3, True)])
def test_limit_counts_phases_and_terminal_final_phase_is_not_truncated(rounds, truncated):
    game = ChoiceGame(rounds=rounds)
    runtime = make_runtime(game, max_turns=1)
    players = [ScriptedPlayer("A"), ScriptedPlayer("B"), ScriptedPlayer("C")]
    loop = SimultaneousLoop(game, runtime, players)
    result = loop.run()
    assert result.final_state["round"] == 1
    assert result.truncated_by_max_turns is truncated
    assert [len(player.calls) for player in players] == [1, 1, 1]
    exhausted = loop.run_phase(result.final_state)
    assert exhausted.truncated_by_max_turns is truncated
    assert exhausted.events == []
    assert exhausted.final_state == result.final_state
    assert len(resolutions(runtime)) == 1


def test_zero_phase_budget_and_already_terminal_setup_make_no_calls():
    for rounds, max_turns, truncated in [(1, 0, True), (0, 10, False)]:
        game = ChoiceGame(rounds=rounds)
        runtime = make_runtime(game, max_turns=max_turns)
        players = [ScriptedPlayer("A")]
        result = game.run(runtime, players)
        assert result.truncated_by_max_turns is truncated
        assert not players[0].calls
        assert not runtime.events
        assert runtime.mechanic == "simultaneous"


def test_setup_handoff_and_custom_single_then_multiple_participant_phases():
    game = ChoiceGame(rounds=2)
    initial = {"round": 0, "choices": {}, "secrets": {"A": ["a"], "B": ["b"]}, "_private": 1}
    runtime = make_runtime(game, initial_state=initial)
    players = [ScriptedPlayer("A"), ScriptedPlayer("B")]
    loop = SimultaneousLoop(game, runtime, players)
    first = loop.run_phase(runtime.initial_state, ["B"], resolve=game.resolve_actions)
    second = loop.run_phase(first.final_state, ["A", "B"], resolve=game.resolve_actions)
    assert second.final_state["round"] == 2
    assert game.setup_calls == []
    assert initial["round"] == 0
    assert [event.data["phase_index"] for event in decisions(runtime)] == [0, 1, 1]
    assert [event.data["participants"] for event in resolutions(runtime)] == [["B"], ["A", "B"]]
    assert len(first.events) == 3
    assert len(second.events) == 4
    assert all("_private" not in event.data["state_before"] for event in decisions(runtime))
    assert all("_private" not in event.data["state_after"] for event in resolutions(runtime))


@pytest.mark.parametrize("participants", [[], ["A", "A"], ["Z"], [None], "A"])
def test_invalid_participants_fail_before_player_calls(participants):
    game = ChoiceGame()
    runtime = make_runtime(game)
    player = ScriptedPlayer("A")
    loop = SimultaneousLoop(game, runtime, [player])
    with pytest.raises((TypeError, ValueError)) as caught:
        loop.run_phase(game.setup(["A"], 42), participants)
    assert not player.calls
    assert caught.value.match_context["phase_index"] == 0


@pytest.mark.parametrize("players", [[], [ScriptedPlayer("A"), ScriptedPlayer("A")]])
def test_invalid_roster_fails_at_construction(players):
    game = ChoiceGame()
    with pytest.raises(ValueError, match="unique Player names"):
        SimultaneousLoop(game, make_runtime(game), players)


def test_missing_resolver_fails_before_calls():
    game = ChoiceGame()
    runtime = make_runtime(game)
    player = ScriptedPlayer("A")
    game.resolve_actions = None
    with pytest.raises(TypeError, match="resolve_actions"):
        SimultaneousLoop(game, runtime, [player]).run()
    assert not player.calls


def test_skip_markers_are_recorded_but_resolver_receives_none():
    game = ChoiceGame(rounds=1)
    runtime = make_runtime(game)

    def skip(view, context):
        return ActionResult(
            action="__SKIP_TURN__",
            raw_response="invalid response",
            metadata={"_skip_turn": True, "parser_success": False},
        )

    players = [ScriptedPlayer("A", skip), ScriptedPlayer("B", skip)]
    result = game.run(runtime, players)
    assert result.final_state["choices"] == {"A": None, "B": None}
    assert len(decisions(runtime)) == 2
    assert all(event.data["decision_status"] == "skipped" for event in decisions(runtime))
    resolution = resolutions(runtime)[0].data
    assert resolution["skipped_players"] == ["A", "B"]
    assert resolution["decision_ids"] == [event.data["decision_id"] for event in decisions(runtime)]


def test_abort_preserves_state_and_earlier_decisions():
    game = ChoiceGame()
    runtime = make_runtime(game)

    def abort(view, context):
        raise MatchAbortedError(
            "B",
            ActionParseError(
                ParseResult(success=False, action=None, error="invalid", raw_response="bad")
            ),
            context,
            ParseFailurePolicy.ABORT_MATCH,
        )

    with pytest.raises(MatchAbortedError) as caught:
        game.run(runtime, [ScriptedPlayer("A"), ScriptedPlayer("B", abort)])
    assert caught.value.abort_state["round"] == 0
    assert len(decisions(runtime)) == 1
    assert not resolutions(runtime)


def test_two_player_forfeit_enriches_terminal_state_without_resolution():
    game = ChoiceGame()
    runtime = make_runtime(game)

    def forfeit(view, context):
        raise MatchForfeitedError(
            "B",
            ActionParseError(
                ParseResult(success=False, action=None, error="invalid", raw_response="bad")
            ),
            context,
            ParseFailurePolicy.FORFEIT,
            "A",
        )

    def enrich(state, player, error, policy):
        state["forfeited"] = player
        game.emit_event("forfeit_observed", player=player)
        return state

    game.on_match_forfeited = enrich
    with pytest.raises(MatchForfeitedError) as caught:
        game.run(runtime, [ScriptedPlayer("A"), ScriptedPlayer("B", forfeit)])
    assert caught.value.forfeit_state["forfeited"] == "B"
    assert len(decisions(runtime)) == 1
    assert not resolutions(runtime)
    assert runtime.events[-1].type == "forfeit_observed"
    assert runtime.events[-1].context["phase_index"] == 0


def test_stock_run_reuses_validated_handshake_state():
    game = ChoiceGame(rounds=2)
    initial = {"round": 1, "choices": {"earlier": "B"}, "secrets": {"A": ["retained"]}}
    runtime = make_runtime(game, initial_state=initial)
    player = ScriptedPlayer("A")
    result = game.run(runtime, [player])
    assert game.setup_calls == []
    assert initial["round"] == 1
    assert player.calls[0][0] == {"round": 1, "own_secret": ["retained"]}
    assert result.final_state["round"] == 2


def test_selection_and_resolution_rng_do_not_depend_on_collection_order():
    results = []
    contexts = []
    for order in [["A", "B"], ["B", "A"]]:
        game = ChoiceGame(rounds=1)
        runtime = make_runtime(game)
        game.get_phase_players = lambda state, names, *, rng, match_context: order
        players = [ScriptedPlayer("A"), ScriptedPlayer("B")]
        results.append(game.run(runtime, players))
        contexts.append(
            {
                player.name: (player.calls[0][1].rng_seed, player.calls[0][1].decision_id)
                for player in players
            }
        )
    assert results[0].final_state == results[1].final_state
    assert contexts[0] == contexts[1]
