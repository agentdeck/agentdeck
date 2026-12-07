"""Arithmetic examples independently transcribed from official rate cards (2026-09-11).

No network, credentials, participant calls or stochastic outputs in these tests.
"""

import copy
import math
import pytest

from agentdeck.utils.rate_card import estimate_cost, load_catalog, validate_catalog
from agentdeck.utils.provider_pricing import estimate_provider_cost

DAY = "2026-09-11"


@pytest.mark.parametrize("data", [None, [], "invalid", {"schema_version": 2, "models": {}}])
def test_malformed_catalog_fails_as_validation_error(data):
    with pytest.raises(ValueError):
        validate_catalog(data)


def test_post_response_empty_catalog_becomes_unknown_cost(monkeypatch):
    from agentdeck.utils import rate_card

    original = rate_card.load_catalog
    original.cache_clear()
    monkeypatch.setattr(rate_card.Path, "read_text", lambda *args, **kwargs: "null")
    try:
        result = estimate_provider_cost(
            "openai", "gpt-4o-mini", {"input_tokens": 100, "output_tokens": 10}
        )
        assert result["status"] == "unknown"
        assert result["total_usd"] is None
        assert result["catalog_sha256"] is None
    finally:
        original.cache_clear()


def test_excessive_amount_cannot_emit_nonfinite_json_cost():
    with pytest.raises(ValueError, match="finite JSON"):
        cost("openai", "gpt-4o-mini", {"output_tokens": 10**400})


def cost(provider, model, usage, **kw):
    return estimate_cost(provider, model, usage, price_date=DAY, **kw)


@pytest.mark.parametrize(
    "provider,model,inp,out,expected",
    [
        ("openai", "gpt-4o-mini", 1000000, 1000000, 0.75),
        ("openai", "gpt-5.6-luna", 1000, 1000, 0.0014),
        ("openai", "gpt-5.6-terra", 1000, 1000, 0.014),
        ("openai", "gpt-6-astra", 1000, 1000, 0.06),
        ("anthropic", "claude-sonnet-5", 1000, 1000, 0.012),
        ("anthropic", "claude-fable-5-1", 1000, 1000, 0.06),
        ("google", "gemini-2.5-flash-lite", 1000, 1000, 0.0005),
        ("google", "gemini-3.5-flash", 1000, 1000, 0.0105),
    ],
)
def test_standard_prices(provider, model, inp, out, expected):
    result = cost(provider, model, {"input_tokens": inp, "output_tokens": out})
    assert result["status"] == "known"
    assert result["total_usd"] == pytest.approx(expected)
    assert len(result["catalog_sha256"]) == 64 and result["sources"]


@pytest.mark.parametrize("n,expected", [(200000, 0.26), (200001, 0.5150025)])
def test_google_whole_request_long_context(n, expected):
    result = cost("google", "gemini-2.5-pro", {"input_tokens": n, "output_tokens": 1000})
    assert result["total_usd"] == pytest.approx(expected)


@pytest.mark.parametrize("n,expected", [(272000, 0.556), (272001, 1.106004)])
def test_openai_whole_request_long_context(n, expected):
    result = cost("openai", "gpt-5.6-terra", {"input_tokens": n, "output_tokens": 1000})
    assert result["total_usd"] == pytest.approx(expected)


def test_cached_context_still_triggers_long_tariff():
    r = cost(
        "openai",
        "gpt-5.6-terra",
        {"input_tokens": 1, "cached_input_tokens": 272000, "output_tokens": 1000},
    )
    assert r["context_tokens"] == 272001
    assert r["total_usd"] == pytest.approx(0.1088 + 0.000004 + 0.018)


def test_openai_cache_write_replaces_input_and_reasoning_included_once():
    r = estimate_provider_cost(
        "openai",
        "gpt-5.6-luna",
        {
            "input_tokens": 10000,
            "output_tokens": 1000,
            "input_tokens_details": {"cached_tokens": 6000, "cache_write_tokens": 2000},
            "output_tokens_details": {"reasoning_tokens": 900},
        },
        price_date=DAY,
    )
    assert r["status"] == "known"
    assert r["normalized_usage"]["input_tokens"] == 2000
    assert r["total_usd"] == pytest.approx(0.0004 + 0.00012 + 0.0005 + 0.0012)


def test_anthropic_exclusive_caches_mixed_ttl_new_discount():
    r = estimate_provider_cost(
        "anthropic",
        "claude-fable-5-1",
        {
            "input_tokens": 100,
            "output_tokens": 1000,
            "cache_read_input_tokens": 10000,
            "cache_creation_input_tokens": 5000,
            "cache_creation": {
                "ephemeral_5m_input_tokens": 2000,
                "ephemeral_1h_input_tokens": 3000,
            },
        },
        price_date=DAY,
    )
    assert r["context_tokens"] == 15100
    assert r["total_usd"] == pytest.approx(0.001 + 0.05 + 0.0025 + 0.025 + 0.06)


def test_google_native_cache_reasoning_and_tool_prompt():
    r = estimate_provider_cost(
        "google",
        "gemini-2.5-flash",
        {
            "prompt_token_count": 10000,
            "cached_content_token_count": 8000,
            "tool_use_prompt_token_count": 200,
            "candidates_token_count": 100,
            "thoughts_token_count": 900,
            "traffic_type": "ON_DEMAND",
        },
        service_tier="ON_DEMAND",
        price_date=DAY,
    )
    assert r["status"] == "known"
    assert r["context_tokens"] == 10200
    assert r["total_usd"] == pytest.approx(0.00066 + 0.00024 + 0.0025)


def test_google_multimodal_disjoint_cache():
    r = estimate_provider_cost(
        "google",
        "gemini-3-flash-preview",
        {
            "prompt_token_count": 1100,
            "cached_content_token_count": 200,
            "candidates_token_count": 100,
            "prompt_tokens_details": [
                {"modality": "TEXT", "token_count": 100},
                {"modality": "AUDIO", "token_count": 1000},
            ],
            "cache_tokens_details": [{"modality": "AUDIO", "token_count": 200}],
        },
        endpoint="gemini-api",
        price_date=DAY,
    )
    assert r["total_usd"] == pytest.approx(0.00005 + 0.0008 + 0.00002 + 0.0003)


@pytest.mark.parametrize(
    "provider,model,kw,expected",
    [
        ("openai", "gpt-5.6-luna", {"service_tier": "batch"}, 0.0007),
        ("openai", "gpt-5.6-luna", {"service_tier": "flex"}, 0.0007),
        ("anthropic", "claude-sonnet-5", {"service_tier": "batch"}, 0.006),
        ("anthropic", "claude-opus-5", {"service_tier": "fast"}, 0.06),
        ("anthropic", "claude-opus-5", {"region": "us"}, 0.033),
        ("google", "gemini-3.5-flash", {"region": "non-global"}, 0.01155),
    ],
)
def test_explicit_tiers_and_regions(provider, model, kw, expected):
    assert cost(provider, model, {"input_tokens": 1000, "output_tokens": 1000}, **kw)[
        "total_usd"
    ] == pytest.approx(expected)


def test_batch_concurrency_never_guessed_and_anthropic_fast_support_exact():
    assert (
        cost("anthropic", "claude-opus-4-7", {"input_tokens": 1}, service_tier="fast")["status"]
        == "unknown"
    )
    assert (
        cost("openai", "gpt-6-astra", {"input_tokens": 1}, service_tier="fast", region="eu")[
            "status"
        ]
        == "unknown"
    )


def test_dated_google_direct_promo_versus_vertex_credit():
    usage = {"input_tokens": 1000, "output_tokens": 1000}
    direct = cost("google", "gemini-3.8-flash", usage, endpoint="gemini-api")
    gross = cost("google", "gemini-3.8-flash", usage)
    credited = cost("google", "gemini-3.8-flash", usage, credit_eligible=True)
    later = estimate_cost(
        "google", "gemini-3.8-flash", usage, endpoint="gemini-api", price_date="2027-01-01"
    )
    assert direct["total_usd"] == pytest.approx(0.0045)
    assert gross["total_usd"] == later["total_usd"] == pytest.approx(0.009)
    assert credited["gross_subtotal_usd"] == pytest.approx(0.009)
    assert credited["eligible_credit_usd"] == pytest.approx(0.0045)


def test_credit_does_not_discount_uncovered_storage():
    r = cost(
        "google",
        "gemini-3.6-flash",
        {"input_tokens": 1000, "cache_token_hours": 1000000},
        credit_eligible=True,
    )
    assert r["total_usd"] == pytest.approx(1 + 0.00075)


def test_real_scope_free_allowance_crosses_boundary():
    allowance = {
        "requests": {
            "scope": "project:abc/gemini-3-search",
            "period": "2026-09",
            "source": "operator usage ledger",
            "remaining": 2,
        }
    }
    r = cost("google", "grounding-search-gemini-3", {"requests": 5}, allowances=allowance)
    assert r["total_usd"] == pytest.approx(0.042)
    assert r["line_items"][0]["billable_quantity"] == "3"
    with pytest.raises(ValueError):
        cost(
            "google",
            "grounding-search-gemini-3",
            {"requests": 5},
            allowances={"requests": {"remaining": 5000}},
        )


@pytest.mark.parametrize(
    "provider,model,usage,kw,expected",
    [
        (
            "google",
            "gemini-embedding-2",
            {
                "input_tokens": 1000,
                "image_input_tokens": 1000,
                "audio_input_tokens": 1000,
                "video_input_tokens": 1000,
            },
            {"endpoint": "gemini-api"},
            0.01915,
        ),
        (
            "google",
            "gemini-3.5-live-translate-preview",
            {"audio_input_tokens": 1000, "audio_output_tokens": 1000},
            {"endpoint": "gemini-api"},
            0.0245,
        ),
        (
            "google",
            "gemini-3.1-flash-live-preview",
            {"audio_input_tokens": 1000, "audio_output_tokens": 1000},
            {"endpoint": "gemini-api"},
            0.015,
        ),
        (
            "google",
            "veo-3.1-fast-generate-preview",
            {"seconds": 8},
            {"endpoint": "gemini-api", "variant": "1080p"},
            0.96,
        ),
        ("google", "imagen-4", {"images": 3}, {"endpoint": "vertex"}, 0.12),
        ("openai", "tts-1", {"input_characters": 1000}, {}, 0.015),
        ("openai", "file-search", {"requests": 1000, "gib_days": 5}, {}, 3.0),
        ("anthropic", "managed-agent-runtime", {"seconds": 1800}, {}, 0.04),
    ],
)
def test_other_billing_units(provider, model, usage, kw, expected):
    r = cost(provider, model, usage, **kw)
    assert r["status"] == "known" and r["total_usd"] == pytest.approx(expected)


def test_unknown_not_free_and_known_subtotal_not_total():
    assert cost("openai", "gpt-made-up", {"input_tokens": 10})["total_usd"] is None
    r = cost("google", "gemini-3-flash-preview", {"input_tokens": 1000, "output_tokens": 1000})
    assert r["status"] == "partial" and r["total_usd"] is None
    assert r["known_subtotal_usd"] == pytest.approx(0.0005)
    assert (
        cost(
            "google",
            "gemini-3-flash-preview",
            {"input_tokens": 1000, "output_tokens": 1000},
            endpoint="gemini-api",
        )["status"]
        == "known"
    )


def test_missing_usage_is_not_zero_and_bad_usage_does_not_retry_provider():
    for u in [None, {}, {"input_tokens": -1, "output_tokens": 1}]:
        r = estimate_provider_cost("openai", "gpt-5.6-luna", u, price_date=DAY)
        assert r["status"] == "unknown" and r["total_usd"] is None
    r = estimate_provider_cost(
        "openai", "gpt-5.6-luna", {"input_tokens": 1000, "output_tokens": 100}, price_date=DAY
    )
    assert r["status"] == "partial"


def test_unknown_anthropic_write_ttl_not_assumed_cheap():
    r = estimate_provider_cost(
        "anthropic",
        "claude-sonnet-5",
        {"input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 100},
        price_date=DAY,
    )
    assert r["status"] == "partial" and r["context_tokens"] == 101


@pytest.mark.parametrize("value", [-1, float("inf"), float("nan"), True, 0.1])
def test_invalid_tokens_rejected(value):
    with pytest.raises(ValueError):
        cost("openai", "gpt-4o-mini", {"input_tokens": value})


def test_unsupported_source_before_observation_and_explicit_free():
    assert (
        estimate_cost("openai", "gpt-5.6-luna", {"input_tokens": 1}, price_date="2020-01-01")[
            "status"
        ]
        == "unknown"
    )
    free = cost(
        "google",
        "gemini-2.5-flash",
        {"input_tokens": 1000, "output_tokens": 1000},
        endpoint="gemini-api",
        service_tier="free",
    )
    assert free["status"] == "known" and free["total_usd"] == 0
    assert (
        cost(
            "google",
            "gemini-2.5-flash",
            {"cached_input_tokens": 1},
            endpoint="gemini-api",
            service_tier="free",
        )["status"]
        == "unknown"
    )


def test_catalog_rules_do_not_overlap_at_boundary_or_promo_dates():
    catalog = load_catalog()
    validate_catalog(catalog)
    for key, model in catalog["models"].items():
        for rule in model["offers"]:
            n = rule.get("context_gt", 0) + 1
            args = dict(
                endpoint=rule["endpoint"],
                service_tier=rule["tier"],
                region=rule["region"],
                variant=rule.get("variant", "default"),
                price_date=rule["from"],
                context_tokens=n,
            )
            r = estimate_cost(*key.split("/", 1), {next(iter(rule["prices"])): 0}, **args)
            assert "Ambiguous overlapping price rules" not in r["unresolved"], (key, args)


def test_container_minimum_and_org_allowance():
    r = cost("anthropic", "code-execution", {"container_seconds": 1})
    assert r["total_usd"] == pytest.approx(0.05 / 12)
    zero = cost(
        "anthropic",
        "code-execution",
        {"container_seconds": 1},
        allowances={
            "container_seconds": {
                "remaining": 300,
                "scope": "org",
                "period": "2026-09",
                "source": "ledger",
            }
        },
    )
    assert zero["total_usd"] == 0
    assert (
        cost(
            "anthropic",
            "code-execution",
            {"container_seconds": 1000},
            variant="with-eligible-web-tools",
        )["total_usd"]
        == 0
    )


def test_contract_rates_require_explicit_scope_and_never_follow_request_volume():
    agreement = {
        "id": "contract-123",
        "source": "operator signed rate schedule",
        "provider": "anthropic",
        "model": "claude-sonnet-5",
        "endpoint": "direct",
        "service_tier": "standard",
        "region": "global",
        "variant": "default",
        "from": DAY,
        "until": "2027-01-01",
        "prices": {
            "input_tokens": {"usd": "1.5", "per": 1000000},
            "output_tokens": {"usd": "8", "per": 1000000},
        },
    }
    r = cost(
        "anthropic",
        "claude-sonnet-5",
        {"input_tokens": 1000, "output_tokens": 1000},
        agreement=agreement,
    )
    assert r["total_usd"] == pytest.approx(0.0095) and r["agreement"]["id"] == "contract-123"
    with pytest.raises(ValueError):
        cost(
            "anthropic",
            "claude-sonnet-5",
            {"input_tokens": 1000},
            service_tier="batch",
            agreement=agreement,
        )


def test_accounting_failure_cannot_retry_a_successful_provider_response(monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("catalog missing")

    monkeypatch.setattr("agentdeck.utils.provider_pricing.load_catalog", unavailable)
    monkeypatch.setattr("agentdeck.utils.provider_pricing.estimate_cost", unavailable)
    r = estimate_provider_cost("openai", "gpt-5.6-luna", {"input_tokens": 100, "output_tokens": 10})
    assert r["status"] == "unknown" and r["catalog_sha256"] is None


def test_native_anthropic_fast_mode_is_not_a_standard_tier_price():
    r = estimate_provider_cost(
        "anthropic",
        "claude-opus-5",
        {"input_tokens": 1000, "output_tokens": 1000, "service_tier": "standard"},
        request={"speed": "fast"},
        service_tier="standard",
        price_date=DAY,
    )
    assert r["total_usd"] == pytest.approx(0.06)
