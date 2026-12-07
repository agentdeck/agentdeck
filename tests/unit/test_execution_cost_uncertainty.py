"""Execution accounting for the approved cost-uncertainty amendment."""

import pytest
from types import SimpleNamespace

from agentdeck import ActionOnlyController, AgentDeck, MockPlayer, inspect_provider_call_custody
from agentdeck.core.console import Console, _player_cost_snapshot
from agentdeck.core.types import PlayerResponseUnavailableError, RandomGenerator
from test_e2e_failure_fidelity import PaidFixture, SinglePlayerGame, config, records


class CostGame(SinglePlayerGame):
    def setup(self, players, seed):
        cases = {
            RandomGenerator(value).fork("setup").seed: index
            for index, value in enumerate((30, 31, 32))
        }
        return {**super().setup(players, seed), "cost_case": cases[seed]}


class AccountedPlayer(MockPlayer):
    """Provider-free fixture exercising the provider's agreed accounting fields."""

    def __init__(self, name):
        super().__init__(name, actions=["WAIT"])
        self.total_tokens = 0
        self.total_cost = 0.0
        self.known_total_cost = 0.0
        self._unknown_cost_calls = 0

    def decide(self, game_state, *, turn_context, **kwargs):
        cost = (0.02, None, 0.03)[game_state["cost_case"]]
        self._record_cost(cost)
        return super().decide(game_state, turn_context=turn_context, **kwargs)

    def execute_handshake(self, bundle, context):
        self._record_cost(0.01)
        return super().execute_handshake(bundle, context)

    def _record_cost(self, cost):
        self.total_tokens += 2
        if cost is None:
            self._unknown_cost_calls += 1
            self.total_cost = None
        else:
            self.known_total_cost += cost
            if self.total_cost is not None:
                self.total_cost += cost
        self.last_usage_info = {
            "cost": cost,
            "tokens_used": 2,
            "total_cost": self.total_cost,
            "known_total_cost": self.known_total_cost,
        }


class CostLLM(PaidFixture):
    def decide(self, game_state, *, turn_context, **kwargs):
        self._case = game_state["cost_case"]
        return super().decide(game_state, turn_context=turn_context, **kwargs)

    def _make_api_call(self, messages):
        self._capture_sdk_request("fixture.responses.create", {"messages": messages})
        phase = getattr(self, "_active_phase", None)
        cost = 0.01 if phase == "handshake" else (0.02, None, 0.03)[self._case]
        response = "OK" if phase == "handshake" else "ACTION: WAIT"
        return response, {
            "tokens_used": 2,
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "cost": cost,
            "response_complete": True,
        }


@pytest.mark.parametrize("concurrency", [1, 3])
@pytest.mark.parametrize("previously_unknown", [False, True])
def test_match_cost_is_local_and_player_aggregate_preserves_uncertainty(
    tmp_path, concurrency, previously_unknown
):
    player = AccountedPlayer("C")
    player._record_cost(0.11)
    if previously_unknown:
        player._record_cost(None)
    initial_tokens = player.total_tokens
    with AgentDeck(game=CostGame(), session=config(tmp_path, concurrency)) as deck:
        results = deck.play([player], matches=3, seed=30)
        later = deck.play([player], matches=1, seed=32)[0]

    assert player.total_cost is None
    assert player.known_total_cost == pytest.approx(0.23)
    assert player._unknown_cost_calls == 1 + int(previously_unknown)
    assert player.total_tokens == initial_tokens + 16
    for match, expected, known in zip(results, [0.03, None, 0.04], [0.03, 0.01, 0.04]):
        if expected is None:
            assert match.metadata["cost"] is None
            assert match.metadata["player_costs"]["C"] is None
        else:
            assert match.metadata["cost"] == pytest.approx(expected)
            assert match.metadata["player_costs"]["C"] == pytest.approx(expected)
        assert match.metadata["known_cost_usd"] == pytest.approx(known)
        assert match.metadata["player_known_costs"]["C"] == pytest.approx(known)
    assert later.metadata["cost"] == pytest.approx(0.04)
    assert later.metadata["known_cost_usd"] == pytest.approx(0.04)


@pytest.mark.parametrize("concurrency", [1, 3])
def test_llm_execution_preserves_mixed_cost_and_reused_player_metrics(tmp_path, concurrency):
    player = CostLLM("C", controller=ActionOnlyController(), max_retries=0)
    player._case = 1
    player.get_response("Previous call with unavailable cost")
    player._case = 0
    player.get_response("Previous call with known cost")
    assert player.total_cost is None
    assert player.known_total_cost == pytest.approx(0.02)
    with AgentDeck(game=CostGame(), session=config(tmp_path, concurrency)) as deck:
        matches = deck.play([player], matches=3, seed=30)
    assert player.total_cost is None
    assert player.known_total_cost == pytest.approx(0.10)
    assert player._unknown_cost_calls == 2
    assert player.total_tokens == 16
    assert matches[0].metadata["cost"] == pytest.approx(0.03)
    assert matches[1].metadata["cost"] is None
    assert matches[1].metadata["player_costs"] == {"C": None}
    assert matches[1].metadata["known_cost_usd"] == pytest.approx(0.01)
    assert matches[1].metadata["player_known_costs"]["C"] == pytest.approx(0.01)
    assert matches[2].metadata["cost"] == pytest.approx(0.04)
    saved = {item["seed"]: item["metadata"]["match"] for item in records(tmp_path)}
    assert saved[31]["cost"] is None
    assert saved[31]["known_cost_usd"] == pytest.approx(0.01)
    assert saved[31]["player_known_costs"]["C"] == pytest.approx(0.01)
    assert saved[32]["cost"] == pytest.approx(0.04)
    custody = inspect_provider_call_custody(tmp_path)["usage"]
    assert custody["cost_usd"] is None
    assert custody["known_cost_usd"] == pytest.approx(0.08)


@pytest.mark.parametrize("concurrency", [1, 3])
def test_failed_dispatched_turn_preserves_known_handshake_cost(tmp_path, concurrency):
    class Unavailable(CostLLM):
        def _make_api_call(self, messages):
            if self._active_phase == "turn":
                self._capture_sdk_request("fixture.responses.create", {"messages": messages})
                raise RuntimeError("dispatched but no response")
            return super()._make_api_call(messages)

    player = Unavailable("C", controller=ActionOnlyController(), max_retries=0)
    with AgentDeck(game=CostGame(), session=config(tmp_path, concurrency)) as deck:
        with pytest.raises(PlayerResponseUnavailableError):
            deck.play([player], matches=1, seed=30)
    assert player.total_cost is None
    assert player.known_total_cost == pytest.approx(0.01)
    assert player._unknown_cost_calls == 1
    saved = records(tmp_path)[0]["metadata"]["match"]
    assert saved["cost"] is None
    assert saved["known_cost_usd"] == pytest.approx(0.01)
    assert saved["player_costs"]["C"] is None
    assert saved["player_known_costs"]["C"] == pytest.approx(0.01)


@pytest.mark.parametrize("concurrency", [1, 3])
def test_successful_retry_does_not_erase_uncertain_attempt_cost(tmp_path, concurrency):
    class Retried(CostLLM):
        def _make_api_call(self, messages):
            if self._active_phase == "turn" and not getattr(self, "retried", False):
                self.retried = True
                self._capture_sdk_request("fixture.responses.create", {"messages": messages})
                raise RuntimeError("first dispatched attempt uncertain")
            return super()._make_api_call(messages)

    player = Retried("C", controller=ActionOnlyController(), max_retries=1, retry_delay=0)
    with AgentDeck(game=CostGame(), session=config(tmp_path, concurrency)) as deck:
        match = deck.play([player], matches=1, seed=30)[0]
    assert player.total_cost is None
    assert player.known_total_cost == pytest.approx(0.03)
    assert player._unknown_cost_calls == 1
    assert match.metadata["cost"] is None
    assert match.metadata["known_cost_usd"] == pytest.approx(0.03)
    assert match.metadata["player_costs"]["C"] is None
    custody = inspect_provider_call_custody(tmp_path)["usage"]
    assert custody["cost_usd"] is None
    assert custody["known_cost_usd"] == pytest.approx(0.03)


def test_clone_preserves_uncertain_cost_and_known_subtotal():
    player = AccountedPlayer("C")
    player._record_cost(0.02)
    player._record_cost(None)
    clone = player.clone()
    assert clone.total_cost is None
    assert clone.known_total_cost == pytest.approx(0.02)
    assert clone._unknown_cost_calls == 1
    clone._record_cost(0.03)
    assert clone.total_cost is None
    assert clone.known_total_cost == pytest.approx(0.05)
    assert player.known_total_cost == pytest.approx(0.02)


def test_worker_sync_distinguishes_known_zero_from_unknown():
    player = AccountedPlayer("C")
    baseline = {
        "C": {
            "total_cost": 0.0,
            "known_total_cost": 0.0,
            "unknown_cost_calls": 0,
            "total_tokens": 0,
            "response_times": 0,
        }
    }
    clone = player.clone()
    clone._record_cost(0.0)
    Console._sync_player_metrics(None, [player], [clone], baseline)
    assert player.total_cost == player.known_total_cost == 0.0
    assert player._unknown_cost_calls == 0
    unknown = AccountedPlayer("C")
    unknown._record_cost(None)
    Console._sync_player_metrics(None, [player], [unknown], baseline)
    assert player.total_cost is None
    assert player.known_total_cost == 0.0
    assert player._unknown_cost_calls == 1


def test_legacy_numeric_player_accounting_does_not_gain_stale_subtotal():
    player = SimpleNamespace(name="C", total_cost=0.1, total_tokens=2)
    for total, tokens in [(0.5, 4), (0.7, 6)]:
        baseline = {"C": {**_player_cost_snapshot(player), "total_tokens": player.total_tokens}}
        clone = SimpleNamespace(name="C", total_cost=total, total_tokens=tokens)
        Console._sync_player_metrics(None, [player], [clone], baseline)
        assert player.total_cost == pytest.approx(total)
        assert not hasattr(player, "known_total_cost")
        assert player.total_tokens == tokens
