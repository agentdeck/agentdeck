"""Native SDK boundary, lifecycle, and custody regressions for TypeSafe."""

import json
from types import SimpleNamespace

import pytest

httpx2 = pytest.importorskip("httpx2")
typesafe_sdk = pytest.importorskip("typesafe_sdk")

from agentdeck import (
    AgentDeck,
    AgentDeckConfig,
    ConclusionPolicy,
    FixedDamageGame,
    TypeSafeChoiceController,
    TypeSafePlayer,
)
from agentdeck.core.provider_call_journal import MemoryProviderCallJournal, ProviderCallCustodyError
from agentdeck.core.replay import ReplayEngine
from agentdeck.core.types import ActionParseError, MatchContext, MatchResult, TurnContext
from agentdeck.games.examples.fixed_damage.bots import AttackBot


def answer(question="move", choice="ATTACK", probabilities=None, confidence=0.02):
    return {
        "model": "jev-1.13.0",
        "answers": {
            question: {
                "type": "choice",
                "choice": choice,
                "probabilities": probabilities or {"ATTACK": 0.6, "POTION": 0.4},
                "confidence": confidence,
            }
        },
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


@pytest.fixture
def sdk(monkeypatch):
    """Real SDK and serializer; only its HTTP transport is replaced."""
    state = SimpleNamespace(requests=[], clients=[], configs=[], respond=None)
    real_client = typesafe_sdk.TypeSafeClient

    def handle(request):
        # The SDK compresses larger requests when zstd is available (stdlib on
        # Python 3.14+). Consume the wire encoding like the receiving server.
        body = httpx2.Response(
            200,
            content=request.content,
            headers={"content-encoding": request.headers.get("content-encoding", "identity")},
        ).json()
        state.requests.append(body)
        if state.respond:
            return state.respond(body)
        payload = (
            answer("readiness", "OK", {"OK": 1.0, "NOT_READY": 0.0}, 1.0)
            if "readiness" in body["questions"]
            else answer()
        )
        return httpx2.Response(200, json=payload, headers={"x-typesafe-request-id": "fixture-id"})

    def create(**kwargs):
        state.configs.append(kwargs)
        client = real_client(**kwargs, transport=httpx2.MockTransport(handle))
        state.clients.append(client)
        return client

    monkeypatch.setattr(typesafe_sdk, "TypeSafeClient", create)
    yield state
    for client in state.clients:
        client.close()


def make_player(**kwargs):
    player = TypeSafePlayer("Jev", model="jev-1.13.0", api_key="test-secret", **kwargs)
    player.controller.bind_game(FixedDamageGame(information_level="partial"))
    return player


def turn(player):
    game = FixedDamageGame(information_level="partial")
    state = game.setup(["Jev", "Opponent"], seed=7)
    state["health"]["Opponent"] = 37  # This engine-only value must never reach the API.
    state["potions"]["Jev"] = 0
    return player.decide(
        game.get_view(state, "Jev"),
        turn_context=TurnContext(
            match_id="match-test",
            turn_number=1,
            turn_index=0,
            player="Jev",
            started_at=0,
            duration=0,
        ),
    )


def test_native_request_response_and_partial_information(sdk):
    player = make_player()
    result = turn(player)
    request = sdk.requests[0]
    assert set(request) == {"state", "questions", "model"}
    assert request["state"]["player"] == "Jev"
    assert "37" not in json.dumps(request["state"])
    assert request["questions"]["move"]["criteria"] == {"ATTACK": None, "POTION": None}
    assert result.action == "ATTACK"
    assert result.metadata["probabilities"] == {"ATTACK": 0.6, "POTION": 0.4}
    assert result.metadata["confidence"] == 0.02  # No low-confidence fallback.
    call = player.last_provider_call
    assert call["sdk_request"]["arguments"] == request
    assert json.loads(call["sdk_response"]["response_text"]) == answer()
    assert call["sdk_response"]["response_id"] == "fixture-id"
    assert "test-secret" not in json.dumps(call)
    assert player.last_usage_info["tokens"] == 120
    assert player.last_usage_info["cost"] is None
    assert player.last_usage_info["token_counts"]["basis"] == "reported"
    assert player.last_usage_info["cost_estimate"]["status"] == "unknown"
    assert sdk.configs[0]["retry"].max_retries == 0


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(answers={}),
        lambda p: p["answers"]["move"].update(choice="WAIT"),
        lambda p: p["answers"]["move"].update(type="noul"),
        lambda p: p["answers"]["move"].update(probabilities={"ATTACK": 1}),
        lambda p: p["answers"]["move"].update(probabilities={"ATTACK": 0.4, "POTION": 0.4}),
        lambda p: p["answers"]["move"].update(confidence=float("nan")),
        lambda p: p["answers"]["move"].update(confidence=True),
    ],
)
def test_invalid_answers_are_parse_failures(change):
    controller = TypeSafeChoiceController()
    controller.bind_game(FixedDamageGame())
    payload = answer()
    change(payload)
    result = controller.parse(json.dumps(payload))
    assert not result.success and result.action is None and result.error
    assert not controller.parse("ACTION: ATTACK").success


def test_readiness_casefold_binding_and_noop():
    controller = TypeSafeChoiceController()
    with pytest.raises(RuntimeError):
        controller.parse(json.dumps(answer()))
    controller.bind_game(FixedDamageGame())
    assert controller.parse(json.dumps(answer(choice="attack"))).action == "ATTACK"
    assert (
        controller.parse(
            json.dumps(answer(choice="POTION", probabilities={"ATTACK": 0.1, "POTION": 0.9}))
        ).action
        == "POTION"
    )
    assert controller.validate_handshake(
        json.dumps(answer("readiness", "OK", {"OK": 1, "NOT_READY": 0}))
    ).accepted
    assert not controller.validate_handshake(
        json.dumps(answer("readiness", "NOT_READY", {"OK": 0, "NOT_READY": 1}))
    ).accepted
    assert not controller.validate_handshake("OK").accepted
    with pytest.raises(ValueError, match="exactly match"):
        TypeSafeChoiceController(criteria={"ATTACK": "Hit"}).bind_game(FixedDamageGame())


def test_retries_are_owned_and_recorded_by_agentdeck(sdk):
    def respond(body):
        if len(sdk.requests) == 1:
            return httpx2.Response(503, json={"message": "temporary outage"})
        return httpx2.Response(200, json=answer())

    sdk.respond = respond
    player = make_player(max_retries=1, retry_delay=0)
    turn(player)
    assert len(sdk.requests) == 2
    assert len(player.last_provider_call["attempts"]) == 2
    assert player.last_retries == 1


def test_parse_failure_never_reinfers(sdk):
    sdk.respond = lambda body: httpx2.Response(200, json=answer(choice="WAIT"))
    player = make_player(max_retries=3)
    with pytest.raises(ActionParseError):
        turn(player)
    assert len(sdk.requests) == 1
    assert "WAIT" in player.last_provider_call["sdk_response"]["response_text"]


def test_custody_failure_never_reinfers(sdk):
    class RejectJournal(MemoryProviderCallJournal):
        def commit_response(self, **kwargs):
            raise ProviderCallCustodyError("disk unavailable")

    player = make_player(max_retries=3)
    player.provider_call_journal = RejectJournal()
    with pytest.raises(ProviderCallCustodyError):
        turn(player)
    assert len(sdk.requests) == 1


def test_missing_usage_remains_unknown(sdk):
    payload = answer()
    payload["usage"] = {}
    sdk.respond = lambda body: httpx2.Response(200, json=payload)
    player = make_player()
    turn(player)
    assert "tokens" not in player.last_usage_info
    assert player.last_usage_info["token_counts"]["total_tokens"] is None
    assert player.last_provider_call["sdk_response"]["content_blocks"]["usage"] == {}


def test_clone_config_and_non_generative_conclusions(sdk):
    player = make_player(timeout=12, max_retries=0, context_policy="no_history")
    clone = player.clone()
    assert clone.client is not player.client
    assert clone.describe() == player.describe()
    assert "temperature" not in json.dumps(clone.describe())
    context = MatchContext(
        match_id="test",
        players=["Jev", "Opponent"],
        game_name="FixedDamageGame",
        seed=1,
        handshake_completed=True,
        rng_info={},
    )
    context.conclusion_prompt = "Explain the result"
    result = MatchResult(winner="Jev", final_state={}, events=[], seed=1, metadata={})
    assert player.conclude(result, match_context=context) is None
    assert not sdk.requests


@pytest.mark.parametrize(
    "config",
    [
        {"temperature": 0.2},
        {"max_tokens": 100},
        {"conclusion_template": "Explain"},
        {"timeout": 0},
        {"timeout": float("nan")},
    ],
)
def test_unsupported_configuration_fails_before_client_creation(sdk, config):
    with pytest.raises(ValueError):
        make_player(**config)
    assert not sdk.clients


def test_paired_matches_record_and_replay_native_decisions(sdk, tmp_path):
    player = make_player(max_retries=0)
    config = AgentDeckConfig(
        run_dir=str(tmp_path),
        provider_call_custody="durable",
        pairing_policy="paired_side_swap",
        first_player_policy="fixed",
        conclusion=ConclusionPolicy(enabled=False),
        max_turns=40,
    )
    with AgentDeck(game=FixedDamageGame(information_level="partial"), session=config) as deck:
        results = deck.play(players=[player, AttackBot("Opponent")], matches=2, seed=7)
    assert [match.winner for match in results.matches] == ["Jev", "Opponent"]
    assert len(sdk.requests) == 11  # Two handshakes plus nine game decisions.
    records = list(tmp_path.glob("*/records/match_*.json"))
    assert len(records) == 2
    for path in records:
        raw = path.read_text()
        assert "test-secret" not in raw
        assert '"probabilities"' in raw
        replay = ReplayEngine(json.loads(raw))
        replay.replay([], speed=0)
        assert replay.winner in {"Jev", "Opponent"}
    assert any(len(req["state"]["messages"]) > 2 for req in sdk.requests)


@pytest.mark.parametrize("alias", ["instructions", "prompt"])
def test_instruction_delivery_and_clone_preserve_separate_authorities(sdk, alias):
    player = make_player(**{alias: "A player-specific objective"})
    clone = player.clone()
    assert clone.instructions == player.instructions
    assert clone.client is not player.client
    turn(clone)
    request = sdk.requests[-1]
    assert request["state"]["instructions"] == "A player-specific objective"
    assert request["questions"]["move"]["instructions"] == player.controller.instructions
    assert clone.last_provider_call["composed_input"]["instructions"] == player.instructions
    assert clone.last_provider_call["sdk_request"]["arguments"] == request


def test_type_safe_rejects_targeted_or_dynamic_game_contracts():
    from agentdeck import BattleGame, ChoiceGame

    with pytest.raises(ValueError, match="target"):
        TypeSafeChoiceController().bind_game(BattleGame())

    class Dynamic:
        interaction_protocol = "contract-v1"
        allowed_actions = ["A", "B"]

    with pytest.raises(ValueError, match="dynamic"):
        TypeSafeChoiceController().bind_game(Dynamic())


def test_returned_response_projection_failure_never_reinfers(sdk, monkeypatch):
    from agentdeck import ProviderResponseProjectionError
    from agentdeck.players import typesafe_player

    player = make_player(max_retries=3, retry_delay=0)

    def broken_accounting(*args, **kwargs):
        raise ValueError("projection unavailable")

    monkeypatch.setattr(typesafe_player, "provider_accounting", broken_accounting)
    with pytest.raises(ProviderResponseProjectionError):
        turn(player)
    assert len(sdk.requests) == 1
    assert json.loads(player.last_provider_call["sdk_response"]["response_text"]) == answer()
    assert player.provider_call_journal.entries()[0]["state"] == "response_committed"
