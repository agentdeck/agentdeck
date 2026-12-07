"""Approved pricing amendment: known zero, unavailable totals and provenance."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_llm_player import AuditLLMPlayer

from agentdeck import (
    ActionOnlyController,
    ClaudePlayer,
    FilesystemProviderCallJournal,
    GeminiPlayer,
    GPTPlayer,
)
from agentdeck.core.provider_call_journal import MemoryProviderCallJournal, ProviderCallCustodyError
from agentdeck.core.types import Event, MatchResult, PlayerResponseUnavailableError
from agentdeck.spectators.token_usage import TokenUsageTracker
from agentdeck.utils import pricing


def make_provider(monkeypatch, provider, *, missing_usage=False, retries=0):
    cls = {"openai": GPTPlayer, "anthropic": ClaudePlayer, "google": GeminiPlayer}[provider]
    usage = SimpleNamespace(
        input_tokens=10,
        output_tokens=2,
        total_tokens=12,
        input_tokens_details=SimpleNamespace(cached_tokens=0),
    )
    response = {
        "openai": SimpleNamespace(
            output_text="ACTION: ATTACK",
            output=[],
            status="completed",
            usage=None if missing_usage else usage,
        ),
        "anthropic": SimpleNamespace(
            content=[SimpleNamespace(type="text", text="ACTION: ATTACK")],
            usage=None if missing_usage else usage,
        ),
        # A partial returned usage object is deliberately different from Gemini's
        # documented fallback estimate when the whole object is absent.
        "google": SimpleNamespace(
            text="ACTION: ATTACK",
            usage_metadata=(
                SimpleNamespace(total_token_count=12)
                if missing_usage
                else SimpleNamespace(
                    prompt_token_count=10, candidates_token_count=2, total_token_count=12
                )
            ),
        ),
    }[provider]
    create = Mock(return_value=response)
    client = {
        "openai": SimpleNamespace(responses=SimpleNamespace(create=create)),
        "anthropic": SimpleNamespace(messages=SimpleNamespace(create=create)),
        "google": SimpleNamespace(models=SimpleNamespace(generate_content=create)),
    }[provider]
    monkeypatch.setattr(cls, "_initialize_client", lambda self: setattr(self, "client", client))
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_B64", raising=False)
    kwargs = {"project_id": "fixture-project"} if provider == "google" else {}
    return (
        cls(
            "Probe",
            api_key="fixture-key",
            model="fixture-model",
            **({"location": "global"} if provider == "google" else {}),
            controller=ActionOnlyController(),
            max_retries=retries,
            retry_delay=0,
            **kwargs,
        ),
        create,
    )


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
@pytest.mark.parametrize("tariff", ["known_zero", "missing", "provider_default", "partial_default"])
def test_real_adapter_preserves_cost_availability_and_tariff_provenance(
    monkeypatch,
    tmp_path,
    provider,
    tariff,
):
    model_key = "fixture-model" if tariff == "known_zero" else "_default"
    rates = {"input_cost_per_million": 0.0, "output_cost_per_million": 0.0}
    if tariff == "provider_default":
        rates = {"input_cost_per_million": 2.0, "output_cost_per_million": 5.0}
    if tariff == "partial_default":
        rates.pop("output_cost_per_million")
    monkeypatch.setattr(
        pricing, "_pricing_data", {} if tariff == "missing" else {provider: {model_key: rates}}
    )
    player, create = make_provider(monkeypatch, provider)
    journal_path = tmp_path / "calls"
    player.bind_provider_call_journal(FilesystemProviderCallJournal(journal_path))
    assert player.get_response("Respond") == "ACTION: ATTACK"
    assert create.call_count == 1
    recovered = FilesystemProviderCallJournal(journal_path).entries()
    usage = recovered[0]["result"]["usage_info"]
    assert usage["tokens"] == 12
    if tariff in {"missing", "partial_default", "provider_default"}:
        assert usage["cost"] is None and usage["total_cost"] is None
        assert player.total_cost is None and player.known_total_cost == 0
        assert player._unknown_cost_calls == 1
        assert usage["cost_basis"]["reason"] == "missing_pricing"
    else:
        expected = 0.0 if tariff == "known_zero" else 0.00003
        assert usage["cost"] == pytest.approx(expected)
        assert player.total_cost == pytest.approx(expected)
        assert player.known_total_cost == pytest.approx(expected)
        assert player._unknown_cost_calls == 0
        assert usage["cost_basis"]["kind"] == "category_rate_estimate"
        assert usage["cost_basis"]["currency"] == "USD"
        assert usage["cost_basis"]["rate_source"] == (
            "model" if tariff == "known_zero" else "provider_default"
        )
        assert usage["cost_basis"]["tariff_model"] == model_key


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
def test_missing_usage_cannot_become_known_zero_even_for_zero_tariff(monkeypatch, provider):
    monkeypatch.setattr(
        pricing,
        "_pricing_data",
        {
            provider: {
                "fixture-model": {
                    "input_cost_per_million": 0.0,
                    "output_cost_per_million": 0.0,
                }
            }
        },
    )
    player, create = make_provider(monkeypatch, provider, missing_usage=True)
    player.get_response("Respond")
    assert create.call_count == 1
    assert player.last_usage_info["cost"] is None
    assert player.last_usage_info["cost_basis"]["reason"] == "missing_usage"
    assert player.total_cost is None


def test_known_unknown_known_sequence_remains_uncertain_and_clone_preserves_it(monkeypatch):
    player, _ = make_provider(monkeypatch, "openai")
    known_catalog = {
        "openai": {
            "fixture-model": {
                "input_cost_per_million": 2.0,
                "output_cost_per_million": 5.0,
            }
        }
    }
    for catalog in (known_catalog, {}, known_catalog):
        monkeypatch.setattr(pricing, "_pricing_data", catalog)
        player.get_response("Respond")
    assert player.total_tokens == 36
    assert player.total_cost is None
    assert player.known_total_cost == pytest.approx(0.00006)
    assert player.last_usage_info["cost"] == pytest.approx(0.00003)
    assert player.last_usage_info["total_cost"] is None
    assert player.last_usage_info["known_total_cost"] == pytest.approx(0.00006)
    assert player.get_stats()["known_total_cost"] == pytest.approx(0.00006)
    assert player.get_summary()["total_cost"] is None
    clone = player.clone()
    assert clone.total_cost is None
    assert clone.known_total_cost == pytest.approx(0.00006)
    assert clone._unknown_cost_calls == player._unknown_cost_calls == 1
    clone.get_response("Respond")
    assert clone.total_cost is None
    assert clone.known_total_cost == pytest.approx(0.00009)
    assert player.known_total_cost == pytest.approx(0.00006)


@pytest.mark.parametrize("retry_success", [False, True])
def test_dispatched_failure_marks_uncertain_even_when_retry_returns_known_usage(retry_success):
    player = AuditLLMPlayer(
        "Probe", controller=ActionOnlyController(), max_retries=int(retry_success), retry_delay=0
    )
    original = player._make_api_call
    calls = 0

    def flaky(messages):
        nonlocal calls
        calls += 1
        if calls == 1:
            player._capture_sdk_request("audit.responses.create", {"model": player.model})
            raise ConnectionError("Unknown remote outcome")
        return original(messages)

    player._make_api_call = flaky
    if retry_success:
        player.get_response("Respond")
        assert player.last_usage_info["cost"] == 0.001
        assert player.last_usage_info["total_cost"] is None
    else:
        with pytest.raises(PlayerResponseUnavailableError):
            player.get_response("Respond")
    assert player.total_cost is None
    assert player.known_total_cost == (0.001 if retry_success else 0)
    assert player._unknown_cost_calls == 1
    assert calls == 1 + int(retry_success)


def test_custody_failure_before_dispatch_does_not_invent_uncertain_charge():
    class RejectDispatch(MemoryProviderCallJournal):
        def mark_dispatch_started(self, **kwargs):
            raise ProviderCallCustodyError("dispatch not permitted")

    player = AuditLLMPlayer("Probe", controller=ActionOnlyController())
    player.bind_provider_call_journal(RejectDispatch())
    with pytest.raises(ProviderCallCustodyError):
        player.get_response("Respond")
    assert player.total_cost == player.known_total_cost == 0
    assert player._unknown_cost_calls == 0


@pytest.mark.parametrize("has_returned_usage", [False, True])
def test_tracker_keeps_known_subtotal_but_not_complete_cost_after_uncertain_attempt(
    has_returned_usage,
):
    tracker = TokenUsageTracker()
    provider_call = {
        "call_id": "retry-call",
        "sdk_request": {"sdk": "fixture", "arguments": {"model": "fixture-model"}},
        "attempts": [{"outcome": "failed", "sdk_request": {"method": "fixture.create"}}],
    }
    usage = (
        {
            "call_id": "retry-call",
            "model": "fixture-model",
            "provider": "fixture",
            "cost": 0.1,
            "known_total_cost": 500.0,
            "tokens": 2,
        }
        if has_returned_usage
        else None
    )
    event = Event(
        type="gameplay",
        context={},
        data={
            "player": "Probe",
            "interaction": {
                "usage_info": usage,
                "provider_call": provider_call,
            },
        },
    )
    tracker.on_gameplay(event)
    tracker.on_gameplay(event)
    summary = tracker.get_summary()
    assert summary["total"]["calls"] == 1
    assert summary["total"]["cost"] is None
    assert summary["total"]["known_cost"] == (0.1 if has_returned_usage else 0)
    assert summary["per_player"]["Probe"]["cost"] is None
    assert summary["per_model"]["fixture-model"]["cost"] is None


def test_legacy_float_helper_keeps_compatibility_while_authoritative_path_is_unknown(monkeypatch):
    monkeypatch.setattr(pricing, "_pricing_data", {})
    assert pricing.calculate_cost("fixture", "model", 10, 2) == 0.0
    assert pricing.get_model_pricing("fixture", "model", allow_missing=True) == (0.0, 0.0)
    assert pricing._estimate_cost("fixture", "model", 10, 2)[0] is None


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
def test_malformed_yaml_syntax_fails_before_dispatch(monkeypatch, tmp_path, provider):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "pricing.yaml").write_text("openai: [unterminated\n")
    monkeypatch.setattr(pricing, "__file__", str(tmp_path / "utils" / "pricing.py"))
    monkeypatch.setattr(pricing, "_pricing_data", None)
    player, create = make_provider(monkeypatch, provider, retries=2)
    with pytest.raises(ValueError, match="pricing.yaml parsing failed"):
        player.get_response("Respond")
    create.assert_not_called()
    assert player.total_cost == player.known_total_cost == 0
    assert player._unknown_cost_calls == 0


def test_tracker_terminal_custody_failure_preserves_uncertainty_without_inventing_usage():
    logger = Mock()
    tracker = TokenUsageTracker(logger=logger)
    tracker.on_match_end(MatchResult(None, {}, [], seed=1, metadata={"cost": None}))
    observed = tracker.get_summary()
    summary = observed["total"]
    assert summary["cost"] is None
    assert summary["known_cost"] == 0
    assert summary["calls"] == 0
    assert observed["coverage"]["calls"]["observed"] == 0
    assert observed["coverage"]["calls"]["stream_complete"] is False
    assert observed["coverage"]["cost"]["total_usd"] is None
    tracker.on_batch_end("batch", [])
    assert any("Total Cost: unknown" in str(call) for call in logger.info.call_args_list)
