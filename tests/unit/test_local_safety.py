"""Local-first acceptance: credential errors, real mock SDKs, and interruption."""

import json
import traceback

import httpx
import pytest

from agentdeck import (
    ActionOnlyController,
    AgentDeck,
    ClaudePlayer,
    FixedDamageGame,
    GeminiPlayer,
    GPTPlayer,
    LogLevel,
    MockPlayer,
    StudyExecutionError,
    execute_prepared_study,
    load_study_execution,
    prepare_study,
    select_study,
)
from agentdeck.core.types import PlayerResponseUnavailableError
from test_e2e_failure_fidelity import PaidFixture, SinglePlayerGame, config, records
from test_study import ASSEMBLY_SOURCE, write_study

SENTINEL = "sk-agentdeck-sentinel-NEVER-PERSIST-91&opaque"


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
def test_ls2_sdk_errors_redact_keys_from_tracebacks_logs_and_records(
    monkeypatch, tmp_path, provider
):
    calls = []
    http = httpx

    def denied(request):
        calls.append(request)
        return http.Response(
            503,
            json={
                "error": {
                    "message": f"Rejected credential {SENTINEL}",
                    "status": "UNAVAILABLE",
                    "code": 503,
                }
            },
        )

    transport = httpx.MockTransport(denied)
    kwargs = dict(
        name="Probe",
        model="fixture-model",
        controller=ActionOnlyController(),
        max_tokens=10,
        max_retries=1,
        retry_delay=0,
    )
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)
    if provider == "openai":
        import openai

        original = openai.OpenAI
        monkeypatch.setattr(
            openai,
            "OpenAI",
            lambda **options: original(**options, http_client=httpx.Client(transport=transport)),
        )
        player = GPTPlayer(api_key=SENTINEL, **kwargs)
    elif provider == "anthropic":
        import anthropic
        from anthropic import _base_client

        http = getattr(_base_client, "httpx2", httpx)
        transport = http.MockTransport(denied)
        original = anthropic.Anthropic
        monkeypatch.setattr(
            anthropic,
            "Anthropic",
            lambda **options: original(**options, http_client=http.Client(transport=transport)),
        )
        player = ClaudePlayer(api_key=SENTINEL, **kwargs)
    else:
        from google import genai
        from google.auth.credentials import AnonymousCredentials

        original = genai.Client
        monkeypatch.setenv("GOOGLE_API_KEY", SENTINEL)

        def client(**options):
            options["credentials"] = AnonymousCredentials()
            options["credentials"].token = SENTINEL
            options["http_options"] = {
                **options.get("http_options", {}),
                "client_args": {"transport": transport},
            }
            return original(**options)

        monkeypatch.setattr(genai, "Client", client)
        player = GeminiPlayer(project_id="fixture-project", **kwargs)
    try:
        with pytest.raises(PlayerResponseUnavailableError) as exc:
            player.get_response("Reply OK.")
        rendered = "".join(traceback.format_exception(type(exc.value), exc.value, exc.tb))
        assert SENTINEL not in rendered
        assert "[REDACTED]" in rendered
        assert len(calls) == 2
        assert SENTINEL not in json.dumps(player.provider_call_journal.entries())
        session = config(tmp_path, 1)
        session.log_file_levels = [LogLevel.DEBUG]
        with AgentDeck(game=FixedDamageGame(), session=session) as deck:
            deck.play([player, MockPlayer("Other", actions=["ATTACK"])], matches=1)
        assert records(tmp_path)
        for path in tmp_path.rglob("*"):
            if path.is_file():
                assert SENTINEL.encode() not in path.read_bytes(), path
    finally:
        player.client.close()


def test_ls2_client_initialization_hides_exception_chain(monkeypatch):
    import openai

    def broken(**kwargs):
        raise ValueError(f"SDK construction failed for {kwargs['api_key']}")

    monkeypatch.setattr(openai, "OpenAI", broken)
    with pytest.raises(RuntimeError) as exc:
        GPTPlayer(
            name="Probe", model="fixture", api_key=SENTINEL, controller=ActionOnlyController()
        )
    assert SENTINEL not in "".join(traceback.format_exception(type(exc.value), exc.value, exc.tb))
    assert "[REDACTED]" in str(exc.value)


def test_ls3_redacted_sdk_payload_does_not_claim_exact_capture():
    player = PaidFixture("Probe", api_key=SENTINEL, controller=ActionOnlyController())
    arguments = {"headers": {"Authorization": f"Bearer {SENTINEL}"}, "model": "fixture"}
    player._capture_sdk_request("fixture.create", arguments)
    captured = player._pending_sdk_request
    assert SENTINEL not in json.dumps(captured)
    assert captured["assurance"] == "redacted_before_recording"
    assert captured["arguments_sha256"] == player._sha256_json(captured["arguments"])
    assert SENTINEL in arguments["headers"]["Authorization"]


def test_ls2_invalid_service_account_traceback_does_not_expose_bytes(monkeypatch):
    import base64

    monkeypatch.setenv(
        "GOOGLE_APPLICATION_CREDENTIALS_B64",
        base64.b64encode(SENTINEL.encode() + b"\xff").decode(),
    )
    with pytest.raises(ValueError) as exc:
        GeminiPlayer("Probe", model="fixture", controller=ActionOnlyController())
    rendered = "".join(traceback.format_exception(type(exc.value), exc.value, exc.tb))
    assert SENTINEL not in rendered
    assert "UTF-8 JSON" in rendered


def test_ls6_interrupted_study_preserves_record_and_incomplete_receipt(tmp_path):
    source = ASSEMBLY_SOURCE.replace(
        "def update(self, game_state, player, action, *, rng):\n",
        "def update(self, game_state, player, action, *, rng):\n        raise KeyboardInterrupt()\n",
    )
    manifest = write_study(tmp_path / "study", assembly=source)
    prepared = prepare_study(manifest)
    with pytest.raises(StudyExecutionError) as exc:
        execute_prepared_study(
            manifest,
            prepared,
            select_study(prepared, all_groups=True),
            output_root=tmp_path / "runs",
        )
    assert exc.value.receipt_path.is_file()
    receipt = load_study_execution(exc.value.receipt_path)
    assert receipt.complete is False
    assert receipt.as_dict()["record_count"] == 1
    observed = records(tmp_path / "runs")
    assert len(observed) == 1
    assert observed[0]["final_state"]["done"] is False
    assert observed[0]["metadata"]["match"]["error_type"] == "KeyboardInterrupt"
    assert observed[0]["metadata"]["match"]["outcome"] == "execution_error"


def test_ls7_interrupted_dispatch_retains_uncertain_custody_without_retry(tmp_path):
    class InterruptedPlayer(PaidFixture):
        def _make_api_call(self, messages):
            if self._active_phase == "handshake":
                return super()._make_api_call(messages)
            self._capture_sdk_request("fixture.create", {"messages": messages})
            raise KeyboardInterrupt()

    player = InterruptedPlayer("Probe", api_key="fixture-key", controller=ActionOnlyController())
    with AgentDeck(game=SinglePlayerGame(), session=config(tmp_path, 1)) as deck:
        with pytest.raises(KeyboardInterrupt):
            deck.play([player], matches=100)
        custody = deck.provider_call_journal.entries()
    observed = records(tmp_path)
    assert len(observed) == 1
    assert observed[0]["metadata"]["match"]["cost"] is None
    assert observed[0]["metadata"]["match"]["known_cost_usd"] == 0.01
    assert sorted(entry["state"] for entry in custody) == ["dispatch_started", "response_committed"]


@pytest.mark.parametrize(
    "player,env", [(GPTPlayer, "OPENAI_API_KEY"), (ClaudePlayer, "ANTHROPIC_API_KEY")]
)
def test_missing_credential_is_actionable_without_network(monkeypatch, player, env):
    monkeypatch.delenv(env, raising=False)
    with pytest.raises(ValueError, match=env):
        player("Missing", model="fixture", controller=ActionOnlyController())


def test_google_missing_project_is_actionable(monkeypatch):
    monkeypatch.delenv("VERTEX_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)
    with pytest.raises(ValueError, match="Vertex AI project ID"):
        GeminiPlayer("Missing", model="fixture", controller=ActionOnlyController())


def test_ls4_paid_hundred_match_preview_and_missing_approval_never_construct_players(
    tmp_path, monkeypatch, capsys
):
    from agentdeck.cli import main
    from agentdeck import PlayerFactory
    from test_study import competitive_payload

    source = """from agentdeck import (ActionOnlyController, AgentDeckConfig, Assembly,
        AssemblyRun, FixedDamageGame, GPTPlayer, PlayerFactory)
def create_assembly():
    return Assembly(runs=(AssemblyRun(name="matchup", game=FixedDamageGame(), matches=100,
        session=AgentDeckConfig(max_turns=8, concurrency=1),
        players=tuple(PlayerFactory(GPTPlayer, {"name": name, "model": "fixture-model",
            "controller": ActionOnlyController(), "max_tokens": 64,
            "max_retries": 1, "retry_delay": 0.5}) for name in ("A", "B"))),))
"""
    payload = competitive_payload()
    payload["cells"][0]["assignments"] = [
        {"condition": "action_policy", "target": {"scope": "player", "name": "A"}},
        {"condition": "healing_policy", "target": {"scope": "player", "name": "B"}},
    ]
    manifest = write_study(tmp_path / "study", assembly=source, payload=payload)

    def forbidden(self):
        raise AssertionError("Preview or rejected approval constructed a Player")

    monkeypatch.setattr(PlayerFactory, "create", forbidden)
    assert main(["study", "inspect", str(manifest), "--json"]) == 0
    preview = json.loads(capsys.readouterr().out)["data"]
    assert preview["total_matches"] == 100
    assert preview["estimated_cost_usd"] is None
    limits = preview["execution_groups"][0]["assembly_runs"][0]["limits"]
    assert limits["concurrency"] == 1 and limits["max_turns"] == 8
    assert limits["players"][0]["max_retries"] == 1
    assert (
        main(
            [
                "study",
                "run",
                str(manifest),
                "--all",
                "--approve",
                "unapproved",
                "--output-root",
                str(tmp_path / "runs"),
                "--json",
            ]
        )
        == 3
    )
    assert not (tmp_path / "runs").exists()


def test_ls6_sequential_worker_fallback_preserves_interrupted_record(tmp_path):
    class InterruptedGame(SinglePlayerGame):
        def get_player_order(self, players, *, rng, match_context):
            return players

        def update(self, game_state, player, action, *, rng):
            raise KeyboardInterrupt()

    # An ordering hook routes this configured parallel run to sequential workers.
    with AgentDeck(game=InterruptedGame(), session=config(tmp_path, 2)) as deck:
        with pytest.raises(KeyboardInterrupt):
            deck.play([MockPlayer("Probe", actions=["WAIT"])], matches=3)
    observed = records(tmp_path)
    assert len(observed) == 1
    assert observed[0]["metadata"]["match"]["outcome"] == "execution_error"
    assert observed[0]["metadata"]["match"]["error_type"] == "KeyboardInterrupt"
    assert observed[0]["final_state"]["done"] is False
