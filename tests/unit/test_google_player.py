"""Unit tests for GeminiPlayer credential resolution and request wiring."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest
from google.oauth2 import service_account

from agentdeck import AgentDeck, AgentDeckConfig
from agentdeck.controllers.action_only import ActionOnlyController
from agentdeck.games.examples.fixed_damage import FixedDamageGame
from agentdeck.players.google_player import GeminiPlayer
from agentdeck.players.mock import MockPlayer


def _service_account_payload() -> dict:
    return {
        "type": "service_account",
        "project_id": "agentdeck-gcp-project",
        "private_key_id": "test-key-id",
        "private_key": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n",
        "client_email": "agentdeck@test-project.iam.gserviceaccount.com",
        "client_id": "1234567890",
        "token_uri": "https://oauth2.googleapis.com/token",
    }


def _encoded_service_account(payload: dict) -> str:
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


@pytest.fixture
def gemini_sdk_clients(monkeypatch):
    """Capture the real adapter's client and request arguments without network access."""
    import google.genai

    clients = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.options = kwargs
            self.requests = []
            self.models = self
            clients.append(self)

        def generate_content(self, **kwargs):
            self.requests.append(kwargs)
            prompt = kwargs["contents"][-1].parts[0].text
            return SimpleNamespace(
                text="OK" if "ready to begin" in prompt else "ACTION: ATTACK",
                usage_metadata=SimpleNamespace(
                    prompt_token_count=12, candidates_token_count=4, total_token_count=16
                ),
            )

    monkeypatch.setattr(google.genai, "Client", FakeClient)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)
    return clients


@pytest.mark.parametrize("configuration_source", ["explicit", "environment", "service_account"])
def test_cl1_gemini_clone_preserves_resolved_configuration(
    monkeypatch, gemini_sdk_clients, configuration_source
):
    """CL1: fresh clients retain resolved provider settings and isolated mutable state."""
    kwargs = {}
    monkeypatch.setenv("VERTEX_LOCATION", "global")
    monkeypatch.setenv("VERTEX_PROJECT_ID", "agentdeck-gcp-project")
    if configuration_source == "explicit":
        kwargs = {"project_id": "agentdeck-gcp-project", "location": "global"}
    elif configuration_source == "service_account":
        monkeypatch.delenv("VERTEX_PROJECT_ID")
        monkeypatch.setenv(
            "GOOGLE_APPLICATION_CREDENTIALS_B64",
            _encoded_service_account(_service_account_payload()),
        )
        monkeypatch.setattr(
            service_account.Credentials,
            "from_service_account_info",
            staticmethod(lambda *args, **kwargs: object()),
        )

    player = GeminiPlayer(
        name="Gemini",
        model="gemini-2.5-flash",
        temperature=0.2,
        max_tokens=256,
        controller=ActionOnlyController(),
        generation_config={"thinking_config": {"thinking_budget": 0}, "top_p": 0.8},
        **kwargs,
    )
    player.total_tokens = 32
    player.total_cost = 0.01
    player.response_times = [0.5]
    player._local_history = [{"role": "user", "content": "Previous match"}]
    player.conversation_manager = object()
    player.logger = object()

    monkeypatch.setenv("VERTEX_LOCATION", "us-central1")
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)
    if configuration_source == "explicit":
        monkeypatch.delenv("VERTEX_PROJECT_ID")
    else:
        monkeypatch.setenv("VERTEX_PROJECT_ID", "different-project")
    clone = player.clone()
    sibling = player.clone()

    assert clone.client is not player.client
    assert sibling.client is not clone.client
    for client in gemini_sdk_clients:
        assert client.options["project"] == "agentdeck-gcp-project"
        assert client.options["location"] == "global"
    assert clone.describe()["provider_config"] == player.describe()["provider_config"]
    clone._make_api_call([{"role": "user", "content": "Your turn"}])
    request = clone.client.requests[-1]
    assert request["model"] == player.model
    assert request["config"].temperature == 0.2
    assert request["config"].max_output_tokens == 256
    assert request["config"].thinking_config.thinking_budget == 0
    assert request["config"].top_p == 0.8
    assert clone.get_stats() == player.get_stats()
    assert clone.conversation_manager is None
    assert clone.logger is None
    assert clone._local_history == []
    assert clone.controller is not player.controller
    clone._generation_overrides["thinking_config"]["thinking_budget"] = 128
    clone.response_times.append(1.0)
    for untouched in [player, sibling]:
        assert untouched.describe()["provider_config"]["generation_config"]["thinking_config"] == {
            "thinking_budget": 0
        }
        assert untouched.response_times == [0.5]


@pytest.mark.parametrize("concurrency", [1, 2])
def test_gemini_execution_preserves_provider_settings(
    monkeypatch, tmp_path, gemini_sdk_clients, concurrency
):
    """CL1 / SPEC-PARALLEL: every worker sends the configured request to the SDK."""
    monkeypatch.setenv("VERTEX_PROJECT_ID", "environment-project")
    monkeypatch.setenv("VERTEX_LOCATION", "us-central1")
    player = GeminiPlayer(
        name="Gemini",
        model="gemini-2.5-flash",
        project_id="explicit-project",
        location="global",
        temperature=0.2,
        max_tokens=256,
        controller=ActionOnlyController(),
        generation_config={"thinking_config": {"thinking_budget": 0}},
        instructions="Follow the format exactly.",
    )
    config = AgentDeckConfig(seed=42, concurrency=concurrency, run_dir=tmp_path)
    with AgentDeck(game=FixedDamageGame(max_health=40), session=config) as deck:
        results = deck.play([player, MockPlayer(name="Opponent")], matches=2)

    assert len(results) == 2
    assert all(result.winner in {"Gemini", "Opponent"} for result in results)
    active_clients = [client for client in gemini_sdk_clients if client.requests]
    assert len(active_clients) == concurrency
    assert len(gemini_sdk_clients) == (1 if concurrency == 1 else 3)
    for client in active_clients:
        assert client.options["project"] == "explicit-project"
        assert client.options["location"] == "global"
        for request in client.requests:
            assert request["config"].temperature == 0.2
            assert request["config"].max_output_tokens == 256
            assert request["config"].thinking_config.thinking_budget == 0
            assert request["config"].system_instruction == "Follow the format exactly."


def test_gemini_player_infers_project_id_from_b64_credentials(monkeypatch):
    payload = _service_account_payload()
    monkeypatch.delenv("VERTEX_PROJECT_ID", raising=False)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS_B64", _encoded_service_account(payload))
    monkeypatch.setattr(
        GeminiPlayer,
        "_initialize_client",
        lambda self: setattr(self, "client", object()),
    )

    player = GeminiPlayer(
        name="Gemini",
        model="gemini-2.5-flash",
        location="us-central1",
        controller=ActionOnlyController(),
    )

    assert player._project_id == payload["project_id"]
    assert player._service_account_info == payload


def test_gemini_player_passes_b64_credentials_to_vertex_init(monkeypatch):
    payload = _service_account_payload()
    monkeypatch.delenv("VERTEX_PROJECT_ID", raising=False)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS_B64", _encoded_service_account(payload))

    captured = {}

    fake_credentials = object()

    def fake_from_service_account_info(info, scopes=None):
        captured["service_account_info"] = info
        captured["scopes"] = scopes
        return fake_credentials

    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_info",
        staticmethod(fake_from_service_account_info),
    )
    import google.genai

    class DummyClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

    monkeypatch.setattr(google.genai, "Client", DummyClient)

    GeminiPlayer(
        name="Gemini",
        model="gemini-2.5-flash",
        location="us-central1",
        controller=ActionOnlyController(),
    )

    assert captured["service_account_info"] == payload
    assert captured["scopes"] == [GeminiPlayer._VERTEX_SCOPE]
    assert captured["client_kwargs"]["vertexai"] is True
    assert captured["client_kwargs"]["project"] == payload["project_id"]
    assert captured["client_kwargs"]["location"] == "us-central1"
    assert captured["client_kwargs"]["credentials"] is fake_credentials


def test_gemini_player_rejects_invalid_b64_credentials(monkeypatch):
    monkeypatch.delenv("VERTEX_PROJECT_ID", raising=False)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS_B64", "not-valid-base64")

    with pytest.raises(
        ValueError,
        match="GOOGLE_APPLICATION_CREDENTIALS_B64 must be valid base64-encoded JSON",
    ):
        GeminiPlayer(
            name="Gemini",
            model="gemini-2.5-flash",
            location="us-central1",
            controller=ActionOnlyController(),
        )


def test_gemini_player_passes_generation_config_to_google_sdk(monkeypatch):
    monkeypatch.setenv("VERTEX_PROJECT_ID", "agentdeck-gcp-project")
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)

    captured = {}

    class DummyUsage:
        prompt_token_count = 12
        candidates_token_count = 4
        total_token_count = 16

    class DummyResponse:
        text = "ACTION: ATTACK"
        usage_metadata = DummyUsage()

    class DummyModels:
        def generate_content(self, **kwargs):
            captured["generate_kwargs"] = kwargs
            return DummyResponse()

    def fake_init_client(self):
        self.client = type("DummyClient", (), {"models": DummyModels()})()

    monkeypatch.setattr(GeminiPlayer, "_initialize_client", fake_init_client)

    player = GeminiPlayer(
        name="Gemini",
        model="gemini-2.5-flash",
        location="us-central1",
        controller=ActionOnlyController(),
        generation_config={"thinking_config": {"thinking_budget": 0}},
        instructions="Follow the format exactly.",
    )

    response_text, metadata = player._make_api_call(
        [
            {"role": "user", "content": "Reply with ACTION: ATTACK"},
            {"role": "assistant", "content": "ACTION: ATTACK"},
            {"role": "user", "content": "Reply with ACTION: POTION"},
        ]
    )

    assert response_text == "ACTION: ATTACK"
    assert captured["generate_kwargs"]["model"] == "gemini-2.5-flash"
    contents = captured["generate_kwargs"]["contents"]
    assert [content.role for content in contents] == ["user", "model", "user"]
    assert contents[0].parts[0].text == "Reply with ACTION: ATTACK"
    assert contents[1].parts[0].text == "ACTION: ATTACK"
    assert contents[2].parts[0].text == "Reply with ACTION: POTION"
    config = captured["generate_kwargs"]["config"]
    assert config.temperature == 1.0
    assert config.thinking_config.thinking_budget == 0
    assert config.system_instruction == "Follow the format exactly."
    assert player._pending_sdk_request["method"] == "google.genai.models.generate_content"
    assert player._pending_sdk_request["assurance"] == "sent_to_official_sdk"
    assert player._pending_sdk_request["arguments"]["model"] == "gemini-2.5-flash"
    assert metadata["prompt_tokens"] == 12
    assert metadata["completion_tokens"] == 4
    assert metadata["tokens_used"] == 16


def test_gemini_player_prices_candidates_and_thoughts_as_output(monkeypatch):
    monkeypatch.setenv("VERTEX_PROJECT_ID", "agentdeck-gcp-project")
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)

    captured = {}

    class DummyUsage:
        prompt_token_count = 12
        candidates_token_count = 4
        thoughts_token_count = 6
        total_token_count = 22

    class DummyResponse:
        text = "ACTION: ATTACK"
        usage_metadata = DummyUsage()

    class DummyModels:
        def generate_content(self, **kwargs):
            return DummyResponse()

    def fake_init_client(self):
        self.client = type("DummyClient", (), {"models": DummyModels()})()

    def fake_estimate_cost(**kwargs):
        captured["pricing"] = kwargs
        return 0.123, {"kind": "base_rate_estimate", "currency": "USD"}

    monkeypatch.setattr(GeminiPlayer, "_initialize_client", fake_init_client)
    monkeypatch.setattr("agentdeck.players.google_player._estimate_cost", fake_estimate_cost)
    player = GeminiPlayer(
        name="Gemini",
        model="gemini-2.5-flash",
        controller=ActionOnlyController(),
    )

    _, metadata = player._make_api_call([{"role": "user", "content": "Turn"}])

    assert captured["pricing"]["prompt_tokens"] == 12
    assert captured["pricing"]["completion_tokens"] == 10
    assert metadata["completion_tokens"] == 10
    assert metadata["tokens_used"] == 22
    assert metadata["reasoning_usage"] == {
        "tokens": 6,
        "kind": "thinking",
        "source": "google.generate_content.usage_metadata.thoughts_token_count",
    }
