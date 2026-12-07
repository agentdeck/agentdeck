"""Independent public-API probes retained as regressions after adversarial review."""

import copy
import json

import pytest

from agentdeck import (
    AgentDeck,
    AgentDeckConfig,
    ConclusionPolicy,
    GameStatus,
    MockPlayer,
    Recorder,
    ReplayEngine,
    SimultaneousGame,
    SimultaneousLoop,
)
from agentdeck.core.types import ParseFailurePolicy
from agentdeck.spectators.match_surface import MatchSurfaceProjector


class Capture:
    def __init__(self):
        self.events = []

    def on_event(self, event):
        self.events.append(event)


class Probe(SimultaneousGame):
    instructions = "Select A or B."
    allowed_actions = ["A", "B"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def setup(self, players, seed):
        return {"round": 0, "history": [], "_private": {"keep": 42}}

    def get_player_order(self, players, *, rng, match_context):
        return players

    def get_view(self, state, player):
        return {"round": state["round"], "history": state["history"], "self": player}

    def resolve_actions(self, state, actions, *, rng):
        state["round"] += 1
        state["history"].append(
            {p: a.action if a is not None else None for p, a in actions.items()}
        )
        state["random"] = rng.randint(1, 100000)

    def status(self, state):
        return GameStatus(state["round"] == 2)


def session(root, concurrency=1, max_turns=2):
    return AgentDeckConfig(
        run_dir=str(root),
        seed=771,
        concurrency=concurrency,
        max_turns=max_turns,
        monitors=[],
        log_level=None,
        log_file_levels=[],
        conclusion=ConclusionPolicy(enabled=False),
    )


def players(cls=MockPlayer):
    return [cls(p, actions=["A"]) for p in ["Alpha", "Beta", "Gamma"]]


def play(root, game, roster=None, concurrency=1, max_turns=2, spectators=()):
    with AgentDeck(
        game=game, session=session(root, concurrency, max_turns), spectators=list(spectators)
    ) as deck:
        return deck.play(roster or players(), matches=2 if concurrency > 1 else 1).matches


@pytest.mark.parametrize("concurrency", [1, 2])
def test_precomputed_views_hide_player_mutation_and_actions(tmp_path, concurrency):
    seen = []

    class Mutator(MockPlayer):
        def decide(self, view, *, turn_context, extras=None):
            seen.append((self.name, copy.deepcopy(view)))
            view["history"].append({"leak": self.name})
            return super().decide(view, turn_context=turn_context, extras=extras)

    results = play(tmp_path, Probe(), players(Mutator), concurrency)
    assert all(
        r.final_state["history"] == [{"Alpha": "A", "Beta": "A", "Gamma": "A"}] * 2 for r in results
    )
    assert all(all("leak" not in entry for entry in view["history"]) for _, view in seen)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_custom_composition_subset_and_max_budget(tmp_path, concurrency):
    class Subsets(Probe):
        def run(self, runtime, roster):
            helper = SimultaneousLoop(self, runtime, roster)
            first = helper.run_phase(runtime.initial_state, ["Gamma"])
            second = helper.run_phase(first.final_state, ["Beta", "Alpha"])
            final = helper.run_phase(second.final_state, ["Gamma"])
            assert len(final.events) == 0
            return final

    results = play(tmp_path, Subsets(), concurrency=concurrency)
    for result in results:
        assert result.final_state["history"] == [{"Gamma": "A"}, {"Beta": "A", "Alpha": "A"}]
        assert result.metadata["decision_count"] == 3
        assert result.metadata["turns"] == result.metadata["resolved_phase_count"] == 2
        assert result.metadata["outcome"] == "completed"


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("failure", ["resolver", "validator", "status", "outside_helper"])
def test_committed_state_survives_error_and_replay(tmp_path, concurrency, failure):
    class Failure(Probe):
        def resolve_actions(self, state, actions, *, rng):
            super().resolve_actions(state, actions, rng=rng)
            if state["round"] == 2 and failure in ["resolver", "validator"]:
                state["_private"]["keep"] = 999
                if failure == "resolver":
                    raise ArithmeticError("resolver failed")

        def validate_state(self, state):
            if state["_private"]["keep"] == 999:
                raise ArithmeticError("validation failed")

        def status(self, state):
            if state["round"] == 2 and failure == "status":
                raise ArithmeticError("status failed")
            return super().status(state)

        def run(self, runtime, roster):
            if failure == "outside_helper":
                SimultaneousLoop(self, runtime, roster).run_phase(runtime.initial_state)
                raise ArithmeticError("custom run failed")
            return super().run(runtime, roster)

    capture = Capture()
    recorder = Recorder(output_dir=str(tmp_path / "records"))
    with pytest.raises(ArithmeticError):
        play(tmp_path, Failure(), concurrency=concurrency, spectators=[capture, recorder])
    results = [e.data["result"] for e in capture.events if e.type == "match_end"]
    assert results
    for result in results:
        assert result.final_state["_private"]["keep"] == 42
        assert result.final_state["round"] == (2 if failure == "status" else 1)
        assert result.metadata["outcome"] == "execution_error"
        assert result.metadata["resolved_phase_count"] == result.final_state["round"]
    for path in (tmp_path / "records").glob("match_*.json"):
        data = json.loads(path.read_text())
        replay = Capture()
        ReplayEngine(data).replay([replay], speed=0)
        assert (
            len([e for e in replay.events if e.type == "phase_resolved"])
            == data["metadata"]["match"]["resolved_phase_count"]
        )


@pytest.mark.parametrize("concurrency", [1, 2])
def test_retry_receives_pristine_filtered_input(tmp_path, concurrency):
    observed = []

    class Retry(Probe):
        def on_action_parse_failure(self, player_name, error, turn_context):
            return ParseFailurePolicy.RETRY_ONCE

    class Mutation(MockPlayer):
        def decide(self, view, *, turn_context, extras=None):
            observed.append((self.name, turn_context.turn_number, copy.deepcopy(view)))
            view["history"].append({"leak": "discard this"})
            return super().decide(view, turn_context=turn_context, extras=extras)

    roster = [Mutation("Alpha", actions=["INVALID", "A", "A"]), Mutation("Beta", actions=["A"])]
    results = play(tmp_path, Retry(), roster, concurrency)
    assert all("leak" not in entry for _, _, view in observed for entry in view["history"])
    assert all(r.metadata["resolved_phase_count"] == 2 for r in results)


@pytest.mark.parametrize("recorder_first", [True, False])
def test_interruption_while_publishing_resolution_cannot_undo_observed_commit(
    tmp_path, recorder_first
):
    capture = Capture()
    recorder = Recorder(output_dir=str(tmp_path / "records"))

    class Interrupt:
        def on_phase_resolved(self, event):
            raise KeyboardInterrupt("interrupted while publishing joint resolution")

    with pytest.raises(KeyboardInterrupt):
        play(
            tmp_path,
            Probe(),
            spectators=[capture]
            + ([recorder, Interrupt()] if recorder_first else [Interrupt(), recorder]),
        )
    resolution = next(e for e in capture.events if e.type == "phase_resolved")
    result = next(e.data["result"] for e in capture.events if e.type == "match_end")
    stored = json.loads(next((tmp_path / "records").glob("match_*.json")).read_text())
    print(
        "OBSERVED",
        resolution.data["state_after"]["round"],
        "FINAL",
        result.final_state["round"],
        "STORED_PHASES",
        len([e for e in stored["events"] if e["type"] == "phase_resolved"]),
        "META_PHASES",
        result.metadata["resolved_phase_count"],
    )
    assert result.final_state["round"] == resolution.data["state_after"]["round"]
    assert result.metadata["resolved_phase_count"] == 1


@pytest.mark.parametrize("recorder_first", [True, False])
def test_interruption_while_publishing_decision_keeps_match_custody(tmp_path, recorder_first):
    capture = Capture()
    recorder = Recorder(output_dir=str(tmp_path / "records"))

    class Interrupt:
        def on_gameplay(self, event):
            raise KeyboardInterrupt("interrupted while publishing decision")

    with pytest.raises(KeyboardInterrupt):
        play(
            tmp_path,
            Probe(),
            spectators=[capture]
            + ([recorder, Interrupt()] if recorder_first else [Interrupt(), recorder]),
        )
    result = next(e.data["result"] for e in capture.events if e.type == "match_end")
    stored = json.loads(next((tmp_path / "records").glob("match_*.json")).read_text())
    print(
        "STORED_DECISIONS",
        len([e for e in stored["events"] if e["type"] == "gameplay"]),
        "META_DECISIONS",
        result.metadata["decision_count"],
        "RESULT_DECISIONS",
        len([e for e in result.events if e.type == "gameplay"]),
    )
    assert result.metadata["decision_count"] == 1
    assert len([e for e in result.events if e.type == "gameplay"]) == 1
