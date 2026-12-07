"""Public execution and custody acceptance for simultaneous phases (SM1–SM10)."""

import copy
import json
from types import SimpleNamespace

import pytest

from agentdeck import (
    AgentDeck,
    AgentDeckConfig,
    GameStatus,
    GPTPlayer,
    HumanPlayer,
    MockPlayer,
    Recorder,
    SimultaneousGame,
    SimultaneousLoop,
)
from agentdeck.controllers import ActionOnlyController
from agentdeck.core.replay import ReplayEngine
from agentdeck.core.session import ConclusionPolicy
from agentdeck.core.types import MatchAbortedError, ParseFailurePolicy
from agentdeck.spectators import StatsTracker, TokenUsageTracker


class PrivateSum(SimultaneousGame):
    """An abstract state probe: private inputs and one public total per phase."""

    instructions = "Choose ONE or TWO. All choices contribute to the same total."
    allowed_actions = ["ONE", "TWO"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def __init__(self, phases=2, fail_resolution=False, policy=ParseFailurePolicy.ABORT_MATCH):
        super().__init__()
        self.phases = phases
        self.fail_resolution = fail_resolution
        self.policy = policy

    def setup(self, players, seed=None):
        return {
            "phase": 0,
            "total": 0,
            "secrets": {name: f"SECRET_{name}" for name in players},
            "_private_cache": "retain-on-error",
        }

    def get_player_order(self, players, *, rng, match_context):
        return list(players)

    def get_view(self, state, player):
        return {
            "phase": state["phase"],
            "total": state["total"],
            "your_secret": state["secrets"][player],
        }

    def resolve_actions(self, state, actions, *, rng):
        state["total"] += sum(
            {"ONE": 1, "TWO": 2}[action.action] for action in actions.values() if action
        )
        state["phase"] += 1
        if self.fail_resolution and state["phase"] == 2:
            state["total"] = 999
            raise LookupError("joint resolution failed")

    def status(self, state):
        return GameStatus(state["phase"] >= self.phases)

    def on_action_parse_failure(self, player_name, error, turn_context):
        return self.policy


class Capture:
    def __init__(self):
        self.events = []

    def on_event(self, event):
        self.events.append(event)


def config(root, concurrency=1, **kwargs):
    return AgentDeckConfig(
        run_dir=str(root),
        seed=81,
        concurrency=concurrency,
        monitors=[],
        log_level=None,
        log_file_levels=[],
        conclusion=ConclusionPolicy(enabled=True),
        **kwargs,
    )


def roster():
    return [MockPlayer(name, actions=["ONE"]) for name in ("A", "B", "C")]


def structural(events):
    return [(e.type, e.data) for e in events if e.type in {"gameplay", "phase_resolved"}]


@pytest.mark.parametrize("concurrency", [1, 2])
def test_public_match_record_replay_and_lifecycle_agree(tmp_path, concurrency):
    recorder = Recorder(output_dir=str(tmp_path / "records"))
    stats = StatsTracker()
    with AgentDeck(
        game=PrivateSum(), session=config(tmp_path, concurrency), spectators=[recorder, stats]
    ) as deck:
        matches = deck.play(roster(), matches=2).matches
    records = {
        json.loads(p.read_text())["metadata"]["match_id"]: p
        for p in (tmp_path / "records").glob("match_*.json")
    }
    assert len(records) == 2
    batches = [json.loads(p.read_text()) for p in (tmp_path / "records").glob("batch_*.json")]
    assert len(batches) == 1
    assert len(batches[0]["match_refs"]) == 2
    assert stats.draws == 0
    for result in matches:
        assert result.final_state["total"] == 6
        assert result.metadata["outcome"] == "completed"
        assert result.metadata["decision_count"] == 6
        assert result.metadata["turns"] == result.metadata["resolved_phase_count"] == 2
        assert result.metadata["first_player"] is None
        facts = structural(result.events)
        assert [kind for kind, _ in facts] == ["gameplay"] * 3 + ["phase_resolved"] + [
            "gameplay"
        ] * 3 + ["phase_resolved"]
        for kind, data in facts:
            if kind == "gameplay":
                assert data["state_before"] == data["state_after"]
                prompt = data["interaction"]["prompt_text"]
                assert f"SECRET_{data['player']}" in prompt
                assert all(
                    f"SECRET_{name}" not in prompt for name in "ABC" if name != data["player"]
                )
            else:
                assert not {"interaction", "usage_info", "action", "player"} & data.keys()
                assert len(set(data["decision_ids"])) == 3
        conclusions = [e for e in result.events if e.type == "player_conclusion"]
        assert len(conclusions) == 3
        assert all(e.data["outcome"] == "No winner declared" for e in conclusions)
        match_id = next(data["match_id"] for _, data in facts)
        record = json.loads(records[match_id].read_text())
        for source in (result, record):
            capture = Capture()
            ReplayEngine(source).replay([capture], speed=0)
            assert structural(capture.events) == facts


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("failure", ["later_player", "resolver", "conclusion", "custom_run"])
def test_failures_keep_exact_collected_evidence_and_last_commit(tmp_path, concurrency, failure):
    class BrokenPlayer(MockPlayer):
        def get_response(self, prompt):
            if self.name == "B" and self.action_index == 1 and failure == "later_player":
                raise LookupError("response source failed")
            return super().get_response(prompt)

        def conclude(self, result, *, match_context):
            if failure == "conclusion":
                result.final_state["total"] = 999
                raise LookupError("reflection failed")
            return super().conclude(result, match_context=match_context)

    class FailingGame(PrivateSum):
        def run(self, runtime, players):
            if failure == "custom_run":
                SimultaneousLoop(self, runtime, players).run_phase(runtime.initial_state)
                raise LookupError("custom run failed outside the helper")
            return super().run(runtime, players)

    capture = Capture()
    recorder = Recorder(output_dir=str(tmp_path / "records"))
    with AgentDeck(
        game=FailingGame(fail_resolution=failure == "resolver"),
        session=config(tmp_path, concurrency),
        spectators=[capture, recorder],
    ) as deck:
        with pytest.raises(LookupError):
            deck.play([BrokenPlayer(n, actions=["ONE"]) for n in "ABC"], matches=2)
    ends = [e.data["result"] for e in capture.events if e.type == "match_end"]
    assert ends
    for result in ends:
        phases = 2 if failure == "conclusion" else 1
        decisions = 3 if failure == "custom_run" else 4 if failure == "later_player" else 6
        assert result.final_state["total"] == 3 * phases
        assert result.final_state["_private_cache"] == "retain-on-error"
        assert result.metadata["outcome"] == "execution_error"
        assert result.metadata["resolved_phase_count"] == phases
        assert result.metadata["decision_count"] == decisions
        if failure == "later_player":
            assert result.metadata["error_context"]["player_name"] == "B"
            assert result.metadata["error_context"]["phase_index"] == 1
        assert len([e for e in result.events if e.type == "gameplay"]) == decisions
        if failure == "conclusion":
            assert result.metadata["terminal_game_state_observed"] is True
    stored = [json.loads(p.read_text()) for p in (tmp_path / "records").glob("match_*.json")]
    assert len(stored) == len(ends)
    for record in stored:
        assert record["metadata"]["match"]["outcome"] == "execution_error"
        assert len([e for e in record["events"] if e["type"] == "gameplay"]) == decisions
        replay = Capture()
        ReplayEngine(record).replay([replay], speed=0)
        assert len(structural(replay.events)) == decisions + phases


@pytest.mark.parametrize("concurrency", [1, 2])
def test_custom_single_then_joint_phase_and_budget(tmp_path, concurrency):
    class Composed(PrivateSum):
        def run(self, runtime, players):
            loop = SimultaneousLoop(self, runtime, players)
            first = loop.run_phase(runtime.initial_state, ["A"])
            if first.truncated_by_max_turns:
                return first
            return loop.run_phase(first.final_state, ["A", "B", "C"])

    for budget, expected_total, outcome in [(1, 1, "truncated"), (2, 4, "completed")]:
        with AgentDeck(
            game=Composed(),
            session=config(tmp_path / str(budget), concurrency, max_turns=budget),
        ) as deck:
            results = deck.play(roster(), matches=2)
        for result in results:
            assert result.final_state["total"] == expected_total
            assert result.metadata["decision_count"] == expected_total
            assert result.metadata["resolved_phase_count"] == budget
            assert result.metadata["outcome"] == outcome


@pytest.mark.parametrize("concurrency", [1, 2])
def test_custom_nonterminal_return_is_incomplete_not_draw(tmp_path, concurrency):
    class ShortRun(PrivateSum):
        def run(self, runtime, players):
            return SimultaneousLoop(self, runtime, players).run_phase(runtime.initial_state)

    stats = StatsTracker()
    with AgentDeck(
        game=ShortRun(), session=config(tmp_path, concurrency), spectators=[stats]
    ) as deck:
        results = deck.play(roster(), matches=2)
    assert all(r.metadata["outcome"] == "incomplete" for r in results)
    assert stats.draws == 0
    assert stats.incomplete_matches == 2


@pytest.mark.parametrize("concurrency", [1, 2])
def test_empty_terminal_game_has_no_fake_decisions_or_winner(tmp_path, concurrency):
    with AgentDeck(game=PrivateSum(phases=0), session=config(tmp_path, concurrency)) as deck:
        results = deck.play(roster(), matches=2)
    for result in results:
        assert result.metadata["decision_count"] == result.metadata["resolved_phase_count"] == 0
        assert result.metadata["outcome"] == "completed"
        assert result.metadata["first_player"] is None
        assert structural(result.events) == []


@pytest.mark.parametrize("concurrency", [1, 2])
def test_sdk_input_usage_custody_and_retry_are_not_duplicated(tmp_path, monkeypatch, concurrency):
    """A real adapter with offline SDK responses, including a paid parse retry."""
    requests = []

    def initialize(player):
        call_index = 0

        def create(**kwargs):
            nonlocal call_index
            call_index += 1
            requests.append(copy.deepcopy(kwargs))
            # Fresh client per Player/match: handshake, invalid decision, retry.
            text = "OK" if call_index == 1 else "invalid" if call_index == 2 else "ACTION: ONE"
            return SimpleNamespace(
                output_text=text,
                model="gpt-4o-mini",
                output=[],
                usage=SimpleNamespace(
                    input_tokens=10,
                    output_tokens=4,
                    total_tokens=14,
                    input_tokens_details=SimpleNamespace(cached_tokens=2),
                    output_tokens_details=SimpleNamespace(reasoning_tokens=1),
                ),
            )

        player.client = SimpleNamespace(responses=SimpleNamespace(create=create))

    monkeypatch.setattr(GPTPlayer, "_initialize_client", initialize)
    player = GPTPlayer(
        "A",
        model="gpt-4o-mini",
        api_key="test-only",
        instructions="Independent instruction",
        controller=ActionOnlyController(),
        context_policy="no_history",
        max_retries=0,
        turn_template="{game_view}\n{controller_format}",
        conclusion_template=None,
    )
    cfg = config(tmp_path, concurrency)
    cfg.conclusion = ConclusionPolicy(enabled=False)
    tracker = TokenUsageTracker()
    recorder = Recorder(output_dir=str(tmp_path / "records"))
    with AgentDeck(
        game=PrivateSum(phases=1, policy=ParseFailurePolicy.RETRY_ONCE),
        session=cfg,
        spectators=[tracker, recorder],
    ) as deck:
        results = deck.play([player, MockPlayer("B", actions=["TWO"])], matches=1)
    result = results.single
    assert len(requests) == 3
    assert result.final_state["total"] == 3
    failures = [e for e in result.events if e.type == "player_action_parse_failed"]
    decisions = [e for e in result.events if e.type == "gameplay"]
    assert len(failures) == 1
    a = next(e for e in decisions if e.data["player"] == "A")
    assert failures[0].data["decision_id"] == a.data["decision_id"]
    assert requests[1]["input"] == requests[2]["input"]
    assert requests[1]["instructions"] == "Independent instruction"
    assert "SECRET_B" not in json.dumps(requests)
    record = json.loads(next((tmp_path / "records").glob("match_*.json")).read_text())
    calls = [
        record["events"][i]["data"]
        for i in range(len(record["events"]))
        if record["events"][i]["type"]
        in {"player_handshake_complete", "player_action_parse_failed", "gameplay"}
    ]
    usage = [d.get("interaction", d).get("usage_info") for d in calls]
    usage = [u for u in usage if u]
    assert len(usage) == 3
    assert sum(u["prompt_tokens"] for u in usage) == 30
    assert sum(u["completion_tokens"] for u in usage) == 12
    assert sum(u["usage_breakdown"]["cache_read_tokens"] for u in usage) == 6
    assert sum(u["usage_breakdown"]["reasoning_tokens"] for u in usage) == 3
    assert result.metadata["cost"] == pytest.approx(sum(u["cost"] for u in usage))
    assert tracker.total_calls == 3
    assert tracker.total_tokens == 42
    assert tracker.total_cost == pytest.approx(result.metadata["cost"])


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("all_skipped", [False, True])
def test_real_broker_skips_remain_markers_not_domain_actions(tmp_path, concurrency, all_skipped):
    players = [
        MockPlayer(n, actions=["INVALID" if all_skipped or n == "B" else "ONE"]) for n in "ABC"
    ]
    with AgentDeck(
        game=PrivateSum(phases=1, policy=ParseFailurePolicy.SKIP_TURN),
        session=config(tmp_path, concurrency),
    ) as deck:
        results = deck.play(players, matches=2)
    for result in results:
        assert result.final_state["total"] == (0 if all_skipped else 2)
        assert result.metadata["decision_count"] == 3
        assert result.metadata["resolved_phase_count"] == 1
        decisions = [e for e in result.events if e.type == "gameplay"]
        resolution = next(e.data for e in result.events if e.type == "phase_resolved")
        skipped = [e for e in decisions if e.data["decision_status"] == "skipped"]
        assert {e.data["player"] for e in skipped} == set(resolution["skipped_players"])
        assert len(resolution["decision_ids"]) == 3
        assert len(skipped) == (3 if all_skipped else 1)


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("policy", [ParseFailurePolicy.ABORT_MATCH, ParseFailurePolicy.RETRY_ONCE])
def test_failed_parse_attempts_do_not_fabricate_joint_resolution(tmp_path, concurrency, policy):
    capture = Capture()
    recorder = Recorder(output_dir=str(tmp_path / "records"))
    with AgentDeck(
        game=PrivateSum(phases=1, policy=policy),
        session=config(tmp_path, concurrency),
        spectators=[capture, recorder],
    ) as deck:
        with pytest.raises(MatchAbortedError):
            deck.play(
                [MockPlayer("A", actions=["ONE"]), MockPlayer("B", actions=["INVALID"])], matches=2
            )
    ends = [e.data["result"] for e in capture.events if e.type == "match_end"]
    assert ends
    for result in ends:
        assert result.metadata["outcome"] == "aborted"
        assert result.metadata["resolved_phase_count"] == 0
        assert result.metadata["decision_count"] == 1
        assert result.final_state["total"] == 0
        failures = [e for e in result.events if e.type == "player_action_parse_failed"]
        assert len(failures) == (2 if policy == ParseFailurePolicy.RETRY_ONCE else 1)
        assert len({e.data["decision_id"] for e in failures}) == 1
        assert len(list((tmp_path / "records").glob("match_*.json"))) == len(ends)


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("player_count", [1, 2, 3])
def test_forfeit_requires_exactly_two_full_roster_players(tmp_path, concurrency, player_count):
    capture = Capture()
    players = [
        MockPlayer(n, actions=["INVALID" if n == "A" else "ONE"]) for n in "ABC"[:player_count]
    ]
    with AgentDeck(
        game=PrivateSum(phases=1, policy=ParseFailurePolicy.FORFEIT),
        session=config(tmp_path, concurrency),
        spectators=[capture],
    ) as deck:
        if player_count == 2:
            results = deck.play(players, matches=2)
            assert all(r.winner == "B" and r.metadata["outcome"] == "forfeit" for r in results)
        else:
            with pytest.raises(ValueError, match="exactly two"):
                deck.play(players, matches=2)
    ends = [e.data["result"] for e in capture.events if e.type == "match_end"]
    assert ends
    assert all(r.metadata["resolved_phase_count"] == 0 for r in ends)
    if player_count != 2:
        assert all(r.winner is None for r in ends)


def test_injected_human_uses_same_private_phase_pipeline(tmp_path):
    prompts = []
    responses = iter(["OK", "ACTION: TWO"])

    def reader(prompt):
        prompts.append(prompt)
        return next(responses)

    human = HumanPlayer("A", controller=ActionOnlyController(), response_reader=reader)
    cfg = config(tmp_path)
    cfg.conclusion = ConclusionPolicy(enabled=False)
    with AgentDeck(game=PrivateSum(phases=1), session=cfg) as deck:
        result = deck.play([human, MockPlayer("B", actions=["ONE"])]).single
    assert result.final_state["total"] == 3
    assert len(prompts) == 2
    assert "SECRET_A" in prompts[1] and "SECRET_B" not in prompts[1]
    human_decision = next(
        e.data for e in result.events if e.type == "gameplay" and e.data["player"] == "A"
    )
    assert human_decision["interaction"]["response_text"] == "ACTION: TWO"
    assert human_decision["interaction"].get("usage_info") is None


@pytest.mark.parametrize("concurrency", [1, 2])
def test_live_monitor_interruption_keeps_decision_in_worker_artifact(tmp_path, concurrency):
    from agentdeck.monitors.base import Monitor

    class StopAfterDecision(Monitor):
        def on_console_worker_turn(self, event):
            raise KeyboardInterrupt("stop after one captured decision")

    capture = Capture()
    recorder = Recorder(output_dir=str(tmp_path / "records"))
    with AgentDeck(
        game=PrivateSum(),
        session=config(tmp_path, concurrency),
        spectators=[capture, recorder],
        runtime_monitors=[StopAfterDecision()],
    ) as deck:
        with pytest.raises(KeyboardInterrupt, match="stop after one"):
            deck.play(roster(), matches=2)
    ends = [event.data["result"] for event in capture.events if event.type == "match_end"]
    assert ends
    for result in ends:
        assert result.metadata["decision_count"] == 1
        assert result.metadata["resolved_phase_count"] == 0
        assert result.final_state["total"] == 0
        assert result.metadata["error_context"]["player_name"] == "A"
    records = [json.loads(p.read_text()) for p in (tmp_path / "records").glob("match_*.json")]
    assert len(records) == len(ends)
    assert all(sum(e["type"] == "gameplay" for e in r["events"]) == 1 for r in records)
