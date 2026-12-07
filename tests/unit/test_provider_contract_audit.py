"""Adversarial regression cases for provider boundary and custody guarantees."""

import base64
import json
import traceback
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentdeck import ActionOnlyController, GPTPlayer
from agentdeck.core.provider_call_journal import ProviderCallCustodyError
from agentdeck.core.secrets import credential_values
from agentdeck.utils import pricing
from test_llm_player import (
    AuditLLMPlayer,
    RejectResponseJournal,
    _make_match_context,
    _make_match_result,
)


@pytest.mark.parametrize("explicit", [False, True])
def test_pca7_conclusion_never_swallows_custody_failure(explicit):
    player = AuditLLMPlayer("Alice", controller=ActionOnlyController(), max_retries=2)
    player.bind_provider_call_journal(RejectResponseJournal())
    context = _make_match_context()
    if explicit:
        context.conclusion_prompt = "Reflect on the match."
    with pytest.raises(ProviderCallCustodyError, match="custody unavailable"):
        player.conclude(_make_match_result(), match_context=context)
    assert len(player.provider_call_journal.entries()) == 1


def test_re4_invalid_adapter_config_propagates_without_retry(monkeypatch):
    monkeypatch.setattr(GPTPlayer, "_initialize_client", lambda self: None)
    player = GPTPlayer(
        "Probe",
        model="fixture",
        api_key="fixture-key",
        controller=ActionOnlyController(),
        max_retries=2,
        retry_delay=0,
        unsupported_parameter=True,
    )
    with pytest.raises(ValueError, match="Unsupported OpenAI"):
        player.get_response("Reply OK.")
    entries = player.provider_call_journal.entries()
    assert len(entries) == 1
    assert entries[0]["provider_outcome"] == "not_dispatched"


def test_re4_postcommit_logger_failure_keeps_original_error_and_response():
    player = AuditLLMPlayer("Probe", controller=ActionOnlyController(), max_retries=2)
    player.logger = Mock()
    player.logger.api_response.side_effect = OSError("log output unavailable")
    with pytest.raises(OSError, match="log output unavailable"):
        player.get_response("Reply OK.")
    entries = player.provider_call_journal.entries()
    assert len(entries) == 1
    assert entries[0]["state"] == "response_committed"
    assert player.total_tokens == 12


def test_ls2_nested_initialization_cause_is_redacted(monkeypatch):
    import openai

    sentinel = "secret-nested-initialization-sentinel"

    def broken(**kwargs):
        try:
            raise ValueError(sentinel)
        except ValueError as exc:
            raise RuntimeError("initialization failed") from exc

    monkeypatch.setattr(openai, "OpenAI", broken)
    with pytest.raises(RuntimeError) as exc:
        GPTPlayer("Probe", model="fixture", api_key=sentinel, controller=ActionOnlyController())
    assert sentinel not in "".join(traceback.format_exception(exc.value))


def test_ls2_wrapped_service_account_material_is_collected(monkeypatch):
    sentinel = "wrapped-private-key-sentinel"
    encoded = base64.b64encode(json.dumps({"private_key": sentinel}).encode()).decode()
    monkeypatch.setenv(
        "GOOGLE_APPLICATION_CREDENTIALS_B64", "\n".join([encoded[:20], encoded[20:]])
    )
    assert sentinel in credential_values()


def test_ls2_provider_observability_redacts_composed_input_and_description():
    sentinel = "secret-observability-sentinel"
    player = AuditLLMPlayer(
        "Probe",
        controller=ActionOnlyController(),
        api_key=sentinel,
        instructions=f"Instructions text {sentinel}",
        auxiliary={"secret": sentinel},
    )
    player.logger = Mock()
    captured_messages = []
    original = player._make_api_call

    def capture(messages):
        captured_messages.extend(messages)
        return original(messages)

    player._make_api_call = capture
    player.get_response(f"Current prompt {sentinel}")
    observable = {
        "journal": player.provider_call_journal.entries(),
        "call": player.last_provider_call,
        "full_prompt": player.last_full_prompt,
        "description": player.describe(),
        "summary": player.get_summary(),
        "logged_request": player.logger.api_request.call_args.kwargs,
    }
    assert sentinel not in json.dumps(observable)
    assert sentinel in json.dumps(captured_messages)
    composed = player.last_provider_call["composed_input"]
    assert composed["assurance"] == "redacted_before_recording"
    assert composed["ordered_messages_sha256"] == player._sha256_json(composed["messages"])


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True])
def test_pricing_v2_v3_reject_nonfinite_or_boolean_tariffs(bad):
    with pytest.raises(ValueError):
        pricing._validate_pricing_structure(
            {
                "fixture": {
                    "model": {
                        "input_cost_per_million": bad,
                        "output_cost_per_million": 1.0,
                    }
                }
            }
        )


def test_pricing_validation_failure_is_not_unknown_price_fallback(monkeypatch):
    def invalid():
        raise ValueError("pricing.yaml validation failed")

    monkeypatch.setattr(pricing, "load_pricing_data", invalid)
    with pytest.raises(ValueError, match="validation failed"):
        pricing.calculate_cost("fixture", "model", 10, 2)


@pytest.mark.parametrize("output_tokens", [None, 0, 17])
def test_or1_pc5_empty_returned_response_commits_usage_without_retry(
    monkeypatch,
    tmp_path,
    output_tokens,
):
    from agentdeck import FilesystemProviderCallJournal

    response = SimpleNamespace(
        output_text="",
        output=[],
        status="incomplete",
        model="fixture-returned",
        id="response-empty",
        incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        max_output_tokens=32,
        usage=(
            None
            if output_tokens is None
            else SimpleNamespace(
                input_tokens=5,
                input_tokens_details=SimpleNamespace(cached_tokens=0),
                output_tokens=output_tokens,
                total_tokens=5 + output_tokens,
            )
        ),
    )
    create = Mock(return_value=response)
    monkeypatch.setattr(
        GPTPlayer,
        "_initialize_client",
        lambda self: setattr(
            self, "client", SimpleNamespace(responses=SimpleNamespace(create=create))
        ),
    )
    player = GPTPlayer(
        "Probe",
        model="gpt-4o-mini",
        api_key="fixture-key",
        controller=ActionOnlyController(),
        max_retries=3,
        retry_delay=0,
    )
    player.bind_provider_call_journal(FilesystemProviderCallJournal(tmp_path / "calls"))
    assert player.get_response("Reply OK.") == ""
    assert create.call_count == 1
    recovered = FilesystemProviderCallJournal(tmp_path / "calls").entries()
    assert len(recovered) == 1
    entry = recovered[0]
    assert entry["state"] == "response_committed"
    sdk_response = entry["result"]["provider_call"]["sdk_response"]
    assert sdk_response["response_text"] == ""
    assert sdk_response["response_complete"] is False
    assert sdk_response["response_id"] == "response-empty"
    assert player._local_history == []
    if output_tokens is None:
        assert sdk_response["usage"]["token_counts"] == {
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
            "basis": "reported",
        }
        assert not any(
            k in sdk_response["usage"] for k in ("input_tokens", "output_tokens", "total_tokens")
        )
        assert entry["result"]["usage_info"]["cost"] is None
        assert "tokens" not in entry["result"]["usage_info"]
    else:
        assert sdk_response["usage"]["output_tokens"] == output_tokens
        assert entry["result"]["usage_info"]["cost"] == pytest.approx(
            5 * 0.15 / 1_000_000 + output_tokens * 0.6 / 1_000_000
        )
        assert player.total_tokens == 5 + output_tokens


def test_or1_empty_response_error_redacts_provider_diagnostic(monkeypatch, tmp_path):
    from agentdeck import FilesystemProviderCallJournal

    sentinel = "secret-response-diagnostic-sentinel"
    response = SimpleNamespace(
        output_text="",
        output=[],
        status=sentinel,
        usage=SimpleNamespace(input_tokens=1, output_tokens=0, total_tokens=1),
    )
    monkeypatch.setattr(
        GPTPlayer,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(
                responses=SimpleNamespace(create=Mock(return_value=response)),
            ),
        ),
    )
    player = GPTPlayer(
        "Probe",
        model="gpt-4o-mini",
        api_key=sentinel,
        controller=ActionOnlyController(),
    )
    player.bind_provider_call_journal(FilesystemProviderCallJournal(tmp_path / "calls"))
    assert player.get_response("Reply OK.") == ""
    assert player.client.responses.create.call_count == 1
    assert sentinel not in json.dumps(player.last_provider_call)
    for path in tmp_path.rglob("*.json"):
        assert sentinel not in path.read_text()


@pytest.mark.parametrize("backend", ["memory", "filesystem"])
def test_pc2_concurrent_duplicate_intent_cannot_overwrite_custody(tmp_path, backend):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from agentdeck import MemoryProviderCallJournal, FilesystemProviderCallJournal

    journal = (
        MemoryProviderCallJournal()
        if backend == "memory"
        else FilesystemProviderCallJournal(tmp_path)
    )
    original = journal._read

    def delayed_read(key):
        result = original(key)
        time.sleep(0.02)
        return result

    journal._read = delayed_read
    start = Event()

    def begin(player):
        start.wait()
        try:
            journal.begin_attempt(call_id="same", attempt_index=1, intent={"player": player})
            return "accepted"
        except ProviderCallCustodyError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(begin, name) for name in ("A", "B")]
        start.set()
        results = [future.result() for future in futures]
    assert sorted(results) == ["accepted", "rejected"]
    assert len(journal.entries()) == 1


@pytest.mark.parametrize("mismatch", ["call_id", "player", "request", "usage_call_id"])
def test_pc8_journal_rejects_response_substitution(mismatch):
    from agentdeck import MemoryProviderCallJournal
    from test_provider_call_journal import _intent, _request, _provider_call, _usage

    journal = MemoryProviderCallJournal()
    journal.begin_attempt(call_id="call-1", attempt_index=1, intent=_intent())
    journal.mark_dispatch_started(call_id="call-1", attempt_index=1, sdk_request=_request())
    provider_call, usage = _provider_call(), _usage()
    if mismatch in {"call_id", "player"}:
        provider_call[mismatch] = "another"
    elif mismatch == "request":
        provider_call["sdk_request"]["arguments"]["model"] = "different-model"
    else:
        usage["call_id"] = "another"
    with pytest.raises(ProviderCallCustodyError, match="identity|request"):
        journal.commit_response(
            call_id="call-1",
            attempt_index=1,
            provider_call=provider_call,
            usage_info=usage,
        )
    assert journal.entries()[0]["state"] == "dispatch_started"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, "not-a-rate", True])
def test_pricing_v2_v3_validate_present_default_tariffs(bad):
    with pytest.raises(ValueError):
        pricing._validate_pricing_structure(
            {
                "fixture": {
                    "_default": {
                        "input_cost_per_million": bad,
                    }
                }
            }
        )


def test_cta2_handshake_plus_recent_preserves_local_handshake_history():
    from agentdeck.core.types import HandshakeContext

    player = AuditLLMPlayer(
        "Alice",
        controller=ActionOnlyController(),
        context_policy={"id": "handshake_plus_recent", "parameters": {"recent_count": 0}},
    )
    context = HandshakeContext(
        match_id="match-local",
        player_name="Alice",
        opponent_names=["Bob"],
        game_name="Fixture",
        seed=1,
        metadata={"game_instructions": "Choose ATTACK."},
    )
    player.test_response = "OK"
    bundle = player.build_handshake_bundle(context)
    player.execute_handshake(bundle, context)
    player.get_response("Next decision")
    messages = player.last_provider_call["composed_input"]["messages"]
    assert messages == [
        {"role": "user", "content": bundle.text},
        {"role": "assistant", "content": "OK"},
        {"role": "user", "content": "Next decision"},
    ]


@pytest.mark.parametrize("bad", [-1, float("nan"), float("inf"), True, "1"])
def test_re1_invalid_retry_delay_fails_before_client_initialization(monkeypatch, bad):
    initialized = Mock()
    monkeypatch.setattr(AuditLLMPlayer, "_initialize_client", initialized)
    with pytest.raises((TypeError, ValueError), match="retry_delay"):
        AuditLLMPlayer("Probe", controller=ActionOnlyController(), retry_delay=bad)
    initialized.assert_not_called()


@pytest.mark.parametrize("parameter", ["frequency_penalty", "presence_penalty", "logit_bias"])
def test_or1_rejects_chat_completions_only_options_before_responses_dispatch(
    monkeypatch, parameter
):
    from openai.resources.responses import Responses
    import inspect

    assert parameter not in inspect.signature(Responses.create).parameters
    calls = Mock()
    monkeypatch.setattr(
        GPTPlayer,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(responses=SimpleNamespace(create=calls)),
        ),
    )
    player = GPTPlayer(
        "Probe",
        model="gpt-4o-mini",
        api_key="fixture-key",
        controller=ActionOnlyController(),
        **{parameter: {} if parameter == "logit_bias" else 0.5},
    )
    with pytest.raises(ValueError, match="Unsupported OpenAI"):
        player.get_response("Reply OK.")
    calls.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        "null",
        '{"cost":NaN}',
        '{"call_id":"other","attempt_index":1,"state":"intent_committed","intent":{}}',
    ],
)
def test_pc6_recovery_rejects_malformed_or_substituted_entries(tmp_path, payload):
    from agentdeck import FilesystemProviderCallJournal

    journal = FilesystemProviderCallJournal(tmp_path)
    journal.begin_attempt(call_id="original", attempt_index=1, intent={"player": "A"})
    path = next(tmp_path.glob("attempt_*.json"))
    path.write_text(payload)
    with pytest.raises(ProviderCallCustodyError):
        FilesystemProviderCallJournal(tmp_path).entries()


def test_pc6_failed_durable_flush_leaves_no_partial_temp_files(monkeypatch, tmp_path):
    from agentdeck import FilesystemProviderCallJournal
    import agentdeck.core.provider_call_journal as journals

    journal = FilesystemProviderCallJournal(tmp_path)

    def fail(_):
        raise OSError("storage flush failed")

    monkeypatch.setattr(journals.os, "fsync", fail)
    with pytest.raises(ProviderCallCustodyError):
        journal.begin_attempt(call_id="original", attempt_index=1, intent={"player": "A"})
    assert list(tmp_path.iterdir()) == []


def test_ma7_openai_preserves_returned_reasoning_content_without_enabling_it(monkeypatch):
    response = SimpleNamespace(
        output_text="ACTION: ATTACK",
        status="completed",
        model="fixture",
        usage=SimpleNamespace(input_tokens=2, output_tokens=4, total_tokens=6),
        output=[
            SimpleNamespace(
                type="reasoning",
                summary=[SimpleNamespace(type="summary_text", text="Declared summary")],
                encrypted_content="opaque-state",
            ),
            SimpleNamespace(
                type="message", content=[SimpleNamespace(type="output_text", text="ACTION: ATTACK")]
            ),
        ],
    )
    create = Mock(return_value=response)
    monkeypatch.setattr(
        GPTPlayer,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(responses=SimpleNamespace(create=create)),
        ),
    )
    player = GPTPlayer(
        "Probe", model="gpt-4o-mini", api_key="fixture-key", controller=ActionOnlyController()
    )
    assert player.get_response("Respond") == "ACTION: ATTACK"
    blocks = player.last_provider_call["sdk_response"]["content_blocks"]
    assert blocks[0] == {
        "type": "reasoning",
        "summary": [{"type": "summary_text", "text": "Declared summary"}],
    }
    assert "opaque-state" not in json.dumps(blocks)
    assert "reasoning" not in create.call_args.kwargs
    assert "include" not in create.call_args.kwargs


def test_ma7_gemini_preserves_returned_thought_parts_without_enabling_them(monkeypatch):
    from agentdeck import GeminiPlayer

    response = SimpleNamespace(
        text="ACTION: ATTACK",
        candidates=[
            SimpleNamespace(
                finish_reason="STOP",
                content=SimpleNamespace(
                    parts=[
                        SimpleNamespace(
                            text="Reported thought", thought=True, thought_signature=b"opaque"
                        ),
                        SimpleNamespace(text="ACTION: ATTACK", thought=False),
                    ]
                ),
            )
        ],
        usage_metadata=SimpleNamespace(
            prompt_token_count=2,
            candidates_token_count=3,
            thoughts_token_count=4,
            total_token_count=9,
        ),
    )
    create = Mock(return_value=response)
    monkeypatch.setattr(
        GeminiPlayer,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(models=SimpleNamespace(generate_content=create)),
        ),
    )
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)
    player = GeminiPlayer(
        "Probe",
        model="gemini-2.5-flash-lite",
        project_id="fixture",
        controller=ActionOnlyController(),
    )
    assert player.get_response("Respond") == "ACTION: ATTACK"
    blocks = player.last_provider_call["sdk_response"]["content_blocks"]
    assert blocks == [
        {"type": "thinking", "thinking": "Reported thought"},
        {"type": "text", "text": "ACTION: ATTACK"},
    ]
    assert "opaque" not in json.dumps(blocks)
    assert create.call_args.kwargs["config"].thinking_config is None


def test_pca4_anthropic_retains_returned_service_tier_and_missing_usage(monkeypatch):
    from agentdeck import ClaudePlayer

    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="ACTION: ATTACK")],
        usage=SimpleNamespace(input_tokens=None, output_tokens=None, service_tier="standard"),
        stop_reason="end_turn",
    )
    create = Mock(return_value=response)
    monkeypatch.setattr(
        ClaudePlayer,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(messages=SimpleNamespace(create=create)),
        ),
    )
    player = ClaudePlayer(
        "Probe",
        model="claude-fixture",
        api_key="fixture-key",
        controller=ActionOnlyController(),
        max_retries=0,
    )
    assert player.get_response("Respond") == "ACTION: ATTACK"
    captured = player.last_provider_call["sdk_response"]
    assert captured["service_tier"] == "standard"
    assert captured["usage"].pop("token_counts") == {
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
        "basis": "reported",
    }
    assert captured["usage"] == {}
    assert player.last_usage_info["cost"] is None
    assert create.call_count == 1


def test_gr3_partial_usage_does_not_fabricate_zero_billing_quantities(monkeypatch):
    from agentdeck import GeminiPlayer

    response = SimpleNamespace(
        text="ACTION: ATTACK", usage_metadata=SimpleNamespace(total_token_count=17)
    )
    create = Mock(return_value=response)
    monkeypatch.setattr(
        GeminiPlayer,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(models=SimpleNamespace(generate_content=create)),
        ),
    )
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)
    player = GeminiPlayer(
        "Probe",
        model="gemini-2.5-flash-lite",
        project_id="fixture",
        controller=ActionOnlyController(),
    )
    player.get_response("Respond")
    recorded_usage = player.last_provider_call["sdk_response"]["usage"]
    assert recorded_usage.pop("token_counts") == {
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": 17,
        "basis": "reported",
    }
    assert recorded_usage == {"total_tokens": 17}
    assert player.last_usage_info["cost"] is None
    assert player.total_tokens == 17


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
def test_pricing_invalid_configuration_fails_before_sdk_dispatch(monkeypatch, provider):
    import importlib
    from agentdeck import ClaudePlayer, GeminiPlayer

    cls = {"openai": GPTPlayer, "anthropic": ClaudePlayer, "google": GeminiPlayer}[provider]
    module = importlib.import_module(cls.__module__)
    create = Mock()
    monkeypatch.setattr(
        cls,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(
                responses=SimpleNamespace(create=create),
                messages=SimpleNamespace(create=create),
                models=SimpleNamespace(generate_content=create),
            ),
        ),
    )
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)

    def invalid():
        raise ValueError("malformed pricing data")

    monkeypatch.setattr(pricing, "load_pricing_data", invalid)
    # The adapter validates the shared snapshot before making billable calls.
    if hasattr(module, "load_pricing_data"):
        monkeypatch.setattr(module, "load_pricing_data", invalid)
    kwargs = {"project_id": "fixture"} if provider == "google" else {"api_key": "fixture-key"}
    player = cls(
        "Probe", model="fixture", controller=ActionOnlyController(), max_retries=0, **kwargs
    )
    with pytest.raises(ValueError, match="malformed pricing data"):
        player.get_response("Respond")
    create.assert_not_called()


def test_re1_cl2_retry_backoff_and_call_correlation(monkeypatch):
    from agentdeck.core.prompt_builder import PromptBundle

    player = AuditLLMPlayer(
        "Probe", controller=ActionOnlyController(), max_retries=2, retry_delay=0.25
    )
    player.logger = Mock()
    pauses = []
    monkeypatch.setattr("agentdeck.players.llm_player.time.sleep", pauses.append)
    original = player._make_api_call
    count = 0

    def flaky(messages):
        nonlocal count
        count += 1
        if count < 3:
            player._capture_sdk_request("audit.create", {"messages": messages})
            raise ConnectionError("transient failure")
        return original(messages)

    player._make_api_call = flaky
    player._active_phase = "handshake"
    player._active_match_id = "match-correlated"
    player._active_turn_number = 0
    _, metadata = player._invoke_model(PromptBundle(text="Respond", blocks=[]), None)
    assert pauses == [0.25, 0.5]
    assert metadata["retries"] == 2
    assert len(metadata["attempt_durations"]) == 3
    assert [entry["attempt_index"] for entry in player.provider_call_journal.entries()] == [1, 2, 3]
    for hook in (player.logger.api_request, player.logger.api_response, player.logger.api_call):
        kwargs = hook.call_args.kwargs
        assert kwargs["call_id"] == metadata["call_id"]
        assert kwargs["match_id"] == "match-correlated"
        assert kwargs["phase"] == "handshake"
        assert kwargs["turn_number"] == 0


@pytest.mark.parametrize(
    "stage,expected_dispatches",
    [("intent_committed", 0), ("dispatch_started", 0), ("response_committed", 1)],
)
def test_pc1_pc6_every_custody_boundary_fails_closed(tmp_path, stage, expected_dispatches):
    from agentdeck import FilesystemProviderCallJournal

    player = AuditLLMPlayer("Probe", controller=ActionOnlyController(), max_retries=2)
    journal = FilesystemProviderCallJournal(tmp_path)
    original_write = journal._write

    def fail_at(key, entry):
        if entry["state"] == stage:
            raise ProviderCallCustodyError("injected storage failure")
        original_write(key, entry)

    journal._write = fail_at
    player.bind_provider_call_journal(journal)
    dispatches = []

    def provider(messages):
        player._capture_sdk_request("audit.create", {"messages": messages})
        dispatches.append(messages)
        return "ACTION: ATTACK", {"tokens_used": 1, "cost": 0.0}

    player._make_api_call = provider
    with pytest.raises(ProviderCallCustodyError, match="injected storage"):
        player.get_response("Respond")
    assert len(dispatches) == expected_dispatches
    assert player._local_history == []
    assert player.total_tokens == 0


@pytest.mark.parametrize(
    "cls_name,env", [("GPTPlayer", "OPENAI_API_KEY"), ("ClaudePlayer", "ANTHROPIC_API_KEY")]
)
def test_cc1_cl1_credentials_and_clone_client_isolation(monkeypatch, cls_name, env):
    import agentdeck

    cls = getattr(agentdeck, cls_name)
    monkeypatch.setenv(env, "environment-fixture-key")
    monkeypatch.setattr(cls, "_initialize_client", lambda self: setattr(self, "client", object()))
    player = cls(
        "Probe",
        model="fixture-model",
        api_key="explicit-fixture-key",
        controller=ActionOnlyController(),
    )
    fallback = cls("Other", model="fixture-model", controller=ActionOnlyController())
    assert player.api_key == "explicit-fixture-key"
    assert fallback.api_key == "environment-fixture-key"
    player.total_tokens, player.total_cost = 12, 0.1
    player.response_times = [0.5]
    player.logger = Mock()
    clone = player.clone()
    assert clone.client is not player.client
    assert clone.api_key == player.api_key
    assert clone.get_stats() == player.get_stats()
    assert clone.response_times is not player.response_times
    assert clone.logger is None and clone.conversation_manager is None
    assert clone.provider_call_journal is not player.provider_call_journal


@pytest.mark.parametrize("provider", ["anthropic", "google"])
def test_explicit_zero_token_limit_is_not_replaced_by_default(monkeypatch, provider):
    from agentdeck import ClaudePlayer, GeminiPlayer

    cls = ClaudePlayer if provider == "anthropic" else GeminiPlayer
    response = (
        SimpleNamespace(
            content=[SimpleNamespace(type="text", text="")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=0),
        )
        if provider == "anthropic"
        else SimpleNamespace(
            text="",
            usage_metadata=SimpleNamespace(
                prompt_token_count=1, candidates_token_count=0, total_token_count=1
            ),
        )
    )
    create = Mock(return_value=response)
    monkeypatch.setattr(
        cls,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(
                messages=SimpleNamespace(create=create),
                models=SimpleNamespace(generate_content=create),
            ),
        ),
    )
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)
    kwargs = {"api_key": "fixture-key"} if provider == "anthropic" else {"project_id": "fixture"}
    player = cls(
        "Probe", model="fixture", controller=ActionOnlyController(), max_tokens=0, **kwargs
    )
    player._make_api_call([{"role": "user", "content": "Respond"}])
    observed = (
        create.call_args.kwargs["max_tokens"]
        if provider == "anthropic"
        else create.call_args.kwargs["config"].max_output_tokens
    )
    assert observed == 0


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("temperature,extra", [(None, 0.7), (0.7, 0.2)])
def test_ar2_ar3_extra_body_cannot_override_declared_temperature(
    monkeypatch, native, temperature, extra
):
    from agentdeck import ClaudePlayer

    calls = []

    def with_native(*, temperature, **kwargs):
        calls.append(kwargs)

    def without_native(*, model, messages, max_tokens, extra_body=None):
        calls.append(extra_body)

    monkeypatch.setattr(
        ClaudePlayer,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(
                messages=SimpleNamespace(create=with_native if native else without_native)
            ),
        ),
    )
    player = ClaudePlayer(
        "Probe",
        model="fixture",
        api_key="fixture-key",
        controller=ActionOnlyController(),
        temperature=temperature,
        extra_body={"temperature": extra},
        max_retries=0,
    )
    with pytest.raises(ValueError, match="temperature conflicts"):
        player.get_response("Respond")
    assert calls == []


@pytest.mark.parametrize("explicit", [False, True])
def test_re3_conclusion_propagates_exhausted_attempts(explicit):
    from agentdeck.core.types import PlayerResponseUnavailableError

    player = AuditLLMPlayer("Probe", controller=ActionOnlyController(), max_retries=0)

    def unavailable(messages):
        player._capture_sdk_request("audit.create", {"messages": messages})
        raise ConnectionError("response unavailable")

    player._make_api_call = unavailable
    context = _make_match_context()
    if explicit:
        context.conclusion_prompt = "Reflect."
    with pytest.raises(PlayerResponseUnavailableError):
        player.conclude(_make_match_result(), match_context=context)
    assert len(player.provider_call_journal.entries()) == 1


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("stage", ["adapter_config", "controller_parse"])
def test_re4_conclusion_propagates_original_programming_error(explicit, stage):
    player = AuditLLMPlayer("Probe", controller=ActionOnlyController(), max_retries=2)
    failure = ValueError("invalid conclusion configuration")

    def fail(*args, **kwargs):
        raise failure

    if stage == "adapter_config":
        player._make_api_call = fail
    else:
        player.controller.parse_conclusion = fail
    context = _make_match_context()
    if explicit:
        context.conclusion_prompt = "Reflect."
    with pytest.raises(ValueError) as caught:
        player.conclude(_make_match_result(), match_context=context)
    assert caught.value is failure
    entries = player.provider_call_journal.entries()
    assert len(entries) == 1
    if stage == "controller_parse":
        assert entries[0]["state"] == "response_committed"
        assert player.total_tokens == 12
    else:
        assert entries[0]["provider_outcome"] == "not_dispatched"
    assert player._active_phase is None


@pytest.mark.parametrize(
    "field",
    [
        "call_id",
        "usage_call_id",
        "player",
        "phase",
        "sdk_request",
        "provider_call",
        "usage_info",
        "dispatch",
    ],
)
def test_pc8_recovered_response_rejects_substituted_inner_identity(tmp_path, field):
    from agentdeck import FilesystemProviderCallJournal
    from test_provider_call_journal import _intent, _provider_call, _request, _usage

    journal = FilesystemProviderCallJournal(tmp_path)
    journal.begin_attempt(call_id="call-1", attempt_index=1, intent=_intent())
    journal.mark_dispatch_started(call_id="call-1", attempt_index=1, sdk_request=_request())
    journal.commit_response(
        call_id="call-1", attempt_index=1, provider_call=_provider_call(), usage_info=_usage()
    )
    path = next(tmp_path.glob("attempt_*.json"))
    entry = json.loads(path.read_text())
    if field == "usage_call_id":
        entry["result"]["usage_info"]["call_id"] = "unrelated-call"
    elif field in {"provider_call", "usage_info"}:
        entry["result"][field] = []
    elif field == "dispatch":
        entry["dispatch"] = {}
    elif field == "sdk_request":
        entry["result"]["provider_call"][field] = {"different": True}
    else:
        entry["result"]["provider_call"][field] = "unrelated-identity"
    path.write_text(json.dumps(entry))
    reader = FilesystemProviderCallJournal(tmp_path)
    with pytest.raises(ProviderCallCustodyError):
        reader.entries()


@pytest.mark.parametrize("dispatch", [False, True])
@pytest.mark.parametrize("field", ["provider_outcome", "error"])
def test_pc7_recovered_failure_cannot_upgrade_or_drop_observed_facts(tmp_path, dispatch, field):
    from agentdeck import FilesystemProviderCallJournal
    from test_provider_call_journal import _intent, _request

    writer = FilesystemProviderCallJournal(tmp_path)
    writer.begin_attempt(call_id="call-1", attempt_index=1, intent=_intent())
    if dispatch:
        writer.mark_dispatch_started(call_id="call-1", attempt_index=1, sdk_request=_request())
    writer.commit_error(call_id="call-1", attempt_index=1, error={"message": "uncertain"})
    path = next(tmp_path.glob("attempt_*.json"))
    entry = json.loads(path.read_text())
    if field == "provider_outcome":
        entry[field] = "not_dispatched" if dispatch else "unknown"
    else:
        del entry[field]
    path.write_text(json.dumps(entry))
    with pytest.raises(ProviderCallCustodyError):
        FilesystemProviderCallJournal(tmp_path).entries()
