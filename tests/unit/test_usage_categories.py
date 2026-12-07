"""Category accounting, SDK preservation and coverage (SPEC-PRICING §13)."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentdeck import ActionOnlyController, GPTPlayer
from agentdeck.core.recorder import APIUsageTracker, Recorder
from agentdeck.core.types import Event, EventType
from agentdeck.spectators.token_usage import TokenUsageTracker
from agentdeck.utils.usage import native_usage, normalize_usage, provider_accounting


def openai_usage(**overrides):
    return dict(
        input_tokens=1000,
        input_tokens_details={"cached_tokens": 400, "cache_write_tokens": 0},
        output_tokens=100,
        output_tokens_details={"reasoning_tokens": 70},
        total_tokens=1100,
        **overrides,
    )


def test_openai_categories_are_disjoint_for_cost_and_reasoning_is_subset():
    usage = openai_usage()
    a = provider_accounting("openai", "gpt-4o-mini", usage)
    assert a["provider_usage"] == usage
    assert a["usage_breakdown"]["input_uncached_tokens"] == 600
    assert a["usage_breakdown"]["output_non_reasoning_tokens"] == 30
    assert a["cost"] == pytest.approx((600 * 0.15 + 400 * 0.075 + 100 * 0.6) / 1e6)
    assert sum(x["cost"] for x in a["cost_breakdown"]["lines"]) == a["cost"]
    assert all(x["category"] != "reasoning_tokens" for x in a["cost_breakdown"]["lines"])
    assert len(a["cost_breakdown"]["catalog_sha256"]) == 64


def test_cache_writes_keep_ttls_and_do_not_rebill_input():
    raw = openai_usage()
    raw["input_tokens_details"].update(
        cache_write_tokens=300,
        cache_write_tokens_details={"ttl_30m_tokens": 100, "ttl_12h_tokens": 200},
    )
    a = provider_accounting("openai", "gpt-6.1-sol", raw)
    assert a["cost"] == pytest.approx((300 * 2 + 400 * 0.1 + 100 * 2.5 + 200 * 5 + 100 * 10) / 1e6)
    del raw["input_tokens_details"]["cache_write_tokens_details"]
    a = provider_accounting("openai", "gpt-6.1-sol", raw)
    assert a["cost"] is None
    assert a["known_cost"] > 0
    assert "missing_usage_or_rate:cache_write_tokens" in a["cost_breakdown"]["unknown_reasons"]


def test_anthropic_input_totals_include_cache_and_both_write_lifetimes():
    raw = dict(
        input_tokens=100,
        cache_read_input_tokens=400,
        cache_creation_input_tokens=500,
        cache_creation={"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 300},
        output_tokens=100,
    )
    a = provider_accounting("anthropic", "claude-sonnet-4-20250514", raw)
    assert a["prompt_tokens"] == 1000
    assert a["tokens_used"] == 1100
    assert a["cost"] == pytest.approx((100 * 3 + 400 * 0.3 + 200 * 3.75 + 300 * 6 + 100 * 15) / 1e6)
    assert a["usage_breakdown"]["reasoning_tokens"] is None


def test_google_output_includes_thoughts_and_input_cache_is_a_subset():
    from google.genai.types import GenerateContentResponseUsageMetadata

    sdk = GenerateContentResponseUsageMetadata(
        prompt_token_count=1000,
        cached_content_token_count=400,
        candidates_token_count=30,
        thoughts_token_count=70,
        total_token_count=1100,
    )
    a = provider_accounting("google", "gemini-2.5-flash-lite", sdk, location="us-central1")
    assert a["completion_tokens"] == 100
    assert a["usage_breakdown"]["output_non_reasoning_tokens"] == 30
    assert a["cost"] == pytest.approx((600 * 0.1 + 400 * 0.01 + 100 * 0.4) / 1e6)
    assert a["provider_usage"]["thoughts_token_count"] == 70


@pytest.mark.parametrize("bad", [-1, True, "", 1.5])
def test_invalid_optional_counters_remain_unknown(bad):
    raw = dict(prompt_token_count=100, candidates_token_count=20, thoughts_token_count=bad)
    a = provider_accounting("google", "gemini-2.5-flash-lite", raw)
    assert a["cost"] is None
    assert a["completion_tokens"] is None
    raw = dict(input_tokens=100, output_tokens=20, cache_read_input_tokens=bad)
    assert provider_accounting("anthropic", "claude-sonnet-4-20250514", raw)["cost"] is None


@pytest.mark.parametrize(
    "context", [{"service_tier": "flex"}, {"tools": True}, {"inference_geo": "us"}]
)
def test_uncovered_billing_modifiers_are_not_reported_as_complete(context):
    a = provider_accounting("openai", "gpt-4o-mini", openai_usage(), **context)
    assert a["cost"] is None
    assert not a["cost_breakdown"]["complete"]


def test_missing_cache_usage_preserves_only_the_known_output_subtotal():
    a = provider_accounting("openai", "gpt-4o-mini", {"input_tokens": 1000, "output_tokens": 100})
    assert a["cost"] is None
    assert a["known_cost"] == pytest.approx(100 * 0.6 / 1e6)
    assert provider_accounting("openai", "unpriced-model", openai_usage())["cost"] is None
    raw = openai_usage()
    raw["total_tokens"] += 5
    assert (
        "unallocated_provider_tokens"
        in provider_accounting("openai", "gpt-4o-mini", raw)["cost_breakdown"]["unknown_reasons"]
    )


def test_native_usage_keeps_future_fields_and_nulls_without_mutation():
    raw = {"future_category": {"tokens": 12}, "missing": None}
    out = native_usage(SimpleNamespace(**raw))
    assert out == raw
    out["future_category"]["tokens"] = 99
    assert raw["future_category"]["tokens"] == 12


def test_real_responses_sdk_usage_survives_adapter_journal_and_recorder(monkeypatch):
    from openai.types.responses import ResponseUsage

    raw = openai_usage()
    sdk = ResponseUsage(**raw)
    response = SimpleNamespace(
        usage=sdk,
        output_text="ACTION: ATTACK",
        output=[],
        model="gpt-4o-mini",
        id="fixture-response",
        status="completed",
    )
    monkeypatch.setattr(
        GPTPlayer,
        "_initialize_client",
        lambda self: setattr(
            self,
            "client",
            SimpleNamespace(responses=SimpleNamespace(create=Mock(return_value=response))),
        ),
    )
    player = GPTPlayer(
        "A", model="gpt-4o-mini", api_key="fixture-key", controller=ActionOnlyController()
    )
    player.get_response("Decide")
    entry = player.provider_call_journal.entries()[0]
    usage = entry["result"]["usage_info"]
    assert usage["provider_usage"]["input_tokens_details"]["cached_tokens"] == 400
    assert player.last_provider_call["sdk_response"]["provider_usage"] == usage["provider_usage"]
    stored = Recorder._normalize_usage_payload(usage)
    assert json.loads(json.dumps(stored))["cost_breakdown"] == usage["cost_breakdown"]
    record = APIUsageTracker()
    tracker = TokenUsageTracker()
    event = Event(
        type=EventType.PLAYER_HANDSHAKE_COMPLETE,
        data={"player": "A", "usage_info": usage},
        context={},
    )
    for _ in range(2):
        record.record(usage)
        tracker.on_player_handshake_complete(event)
    assert record.total_calls == 1
    assert record.category_totals.summary()["tokens"]["reasoning_tokens"]["known_subtotal"] == 70
    assert tracker.get_summary()["categories"] == record.category_totals.summary()
    record.record(
        {"call_id": "old", "tokens": 2, "prompt_tokens": 1, "completion_tokens": 1, "cost": 0}
    )
    assert not record.category_totals.summary()["tokens"]["cache_read_tokens"]["complete"]
    assert record.category_totals.summary()["tokens"]["cache_read_tokens"]["total_calls"] == 2


def test_small_positive_cost_is_not_serialized_as_known_zero():
    usage = {
        "call_id": "tiny",
        "cost": 1e-9,
        "tokens": 1,
        "prompt_tokens": 1,
        "completion_tokens": 0,
    }
    record = APIUsageTracker()
    record.record(usage)
    assert record.summary()["total_cost"] == 1e-9
    spectator = TokenUsageTracker()
    spectator.on_player_handshake_complete(
        Event(
            type="player_handshake_complete", data={"player": "A", "usage_info": usage}, context={}
        )
    )
    assert spectator.get_summary()["total"]["cost"] == 1e-9


@pytest.mark.parametrize("bad", [True, -1, float("nan"), "free"])
def test_category_tariffs_are_validated_before_dispatch(bad):
    from agentdeck.utils.pricing import _validate_pricing_structure

    with pytest.raises(ValueError):
        _validate_pricing_structure(
            {
                "openai": {
                    "fixture": {
                        "input_cost_per_million": 1,
                        "output_cost_per_million": 2,
                        "cached_input_cost_per_million": bad,
                    }
                }
            }
        )


@pytest.mark.parametrize("requested", ["gpt-4o-mini", "unpriced-alias"])
def test_returned_model_does_not_silently_change_catalog_identity(requested):
    accounting = provider_accounting(
        "openai", requested, openai_usage(), provider_model="gpt-4o-2024-08-06"
    )
    cost = accounting["cost_breakdown"]
    assert cost["requested_model"] == cost["tariff_model"] == requested
    assert cost["provider_model"] == "gpt-4o-2024-08-06"
    assert cost["tariff_selection"] == "requested_model_exact_catalog_entry"
    if requested == "unpriced-alias":
        assert cost["total"] is None
        assert "model_tariff_not_catalogued" in cost["unknown_reasons"]
    else:
        assert cost["total"] == pytest.approx((600 * 0.15 + 400 * 0.075 + 100 * 0.6) / 1e6)


@pytest.mark.parametrize(
    "raw, counts",
    [
        ({}, (None, None, None, None)),
        ({"prompt_eval_count": 0, "eval_count": 0}, (0, 0, 0, None)),
        ({"prompt_eval_count": 5}, (5, None, None, None)),
        ({"eval_count": 2}, (None, 2, None, None)),
        ({"prompt_eval_count": 5, "eval_count": 2, "prompt_eval_cached_count": 3}, (5, 2, 7, 3)),
    ],
)
def test_ollama_usage_preserves_returned_counts_without_cloud_tariff(raw, counts):
    # The same requested model string has a tariff under a different provider.
    accounting = provider_accounting("ollama", "gpt-4o-mini", raw)
    breakdown = accounting["usage_breakdown"]
    assert accounting["provider_usage"] == raw
    assert (
        tuple(
            breakdown[key]
            for key in ("input_tokens", "output_tokens", "total_tokens", "cache_read_tokens")
        )
        == counts
    )
    assert accounting["cost"] is None
    assert accounting["known_cost"] == 0
    assert accounting["cost_basis"]["reason"] == "missing_pricing"
    assert "reasoning_tokens" not in breakdown
