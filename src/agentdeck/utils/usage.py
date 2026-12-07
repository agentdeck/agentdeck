"""Provider usage normalization and reproducible category costs (SPEC-PRICING §13)."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any
from dataclasses import dataclass, field

from .pricing import load_pricing_data


def native_usage(value: Any) -> dict:
    """Keep JSON SDK usage fields, including fields not yet normalized by AgentDeck."""

    def project(item):
        if item is None or isinstance(item, (str, bool, int)):
            return item
        if isinstance(item, float):
            return item if math.isfinite(item) else None
        if isinstance(item, dict):
            return {str(k): project(v) for k, v in item.items()}
        if isinstance(item, (tuple, list)):
            return [project(v) for v in item]
        if hasattr(type(item), "model_dump"):
            return project(item.model_dump(mode="json", exclude_none=False))
        if hasattr(item, "__dict__"):
            fields = {
                **{
                    k: v
                    for k, v in vars(type(item)).items()
                    if not k.startswith("_") and not callable(v)
                },
                **vars(item),
            }
            return {k: project(v) for k, v in fields.items() if not k.startswith("_")}
        return None

    result = project(value)
    return result if isinstance(result, dict) else {}


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _optional_count(obj, key):
    """Provider optional counters omit unused categories; invalid values stay unknown."""
    value = obj.get(key)
    return 0 if value is None else _count(value)


def _sum(*values):
    return sum(values) if all(v is not None for v in values) else None


def normalize_usage(provider: str, raw: dict) -> dict:
    """Categories retain inclusive totals and subset semantics; unknown is None."""
    n = lambda key, obj=raw: _count(obj.get(key))
    result = {}
    if provider == "typesafe":
        inp, out = n("input_tokens"), n("output_tokens")
        return {
            "input_tokens": inp,
            "output_tokens": out,
            "total_tokens": _sum(inp, out),
            "input_uncached_tokens": inp,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
        }
    if provider == "ollama":
        inp, out = n("prompt_eval_count"), n("eval_count")
        cached = n("prompt_eval_cached_count")
        return {
            "input_tokens": inp,
            "output_tokens": out,
            "total_tokens": _sum(inp, out),
            "cache_read_tokens": cached,
            "input_uncached_tokens": (
                inp - cached if None not in (inp, cached) and cached <= inp else None
            ),
        }
    if provider == "openai":
        details = raw.get("input_tokens_details") or {}
        output_details = raw.get("output_tokens_details") or {}
        inp, out = n("input_tokens"), n("output_tokens")
        read = n("cached_tokens", details)
        # Legacy Responses usage has no write category; new APIs report it explicitly.
        write = n("cache_write_tokens", details) if "cache_write_tokens" in details else 0
        result["reasoning_tokens"] = n("reasoning_tokens", output_details)
        write_details = details.get("cache_write_tokens_details") or {}
        for ttl in ("30m", "12h"):
            result["cache_write_" + ttl + "_tokens"] = n("ttl_" + ttl + "_tokens", write_details)
    elif provider == "anthropic":
        # The Messages API optional cache counts default to zero when unused.
        read = _optional_count(raw, "cache_read_input_tokens")
        write = _optional_count(raw, "cache_creation_input_tokens")
        inp, out = _sum(n("input_tokens"), read, write), n("output_tokens")
        result["reasoning_tokens"] = n("thinking_tokens", raw.get("output_tokens_details") or {})
        details = raw.get("cache_creation") or {}
        for ttl in ("5m", "1h"):
            result["cache_write_" + ttl + "_tokens"] = n(
                "ephemeral_" + ttl + "_input_tokens", details
            )
    elif provider == "google":
        # Optional protobuf cache/tool counters omit zero; thoughts remain unknown if absent.
        read, write = _optional_count(raw, "cached_content_token_count"), 0
        tools = _optional_count(raw, "tool_use_prompt_token_count")
        inp = _sum(n("prompt_token_count"), tools)
        thoughts = n("thoughts_token_count")
        out = _sum(n("candidates_token_count"), _optional_count(raw, "thoughts_token_count"))
        result["reasoning_tokens"] = thoughts
        result["tool_input_tokens"] = tools
    else:
        return {}
    uncached = inp - read - write if None not in (inp, read, write) else None
    result.update(
        input_tokens=inp,
        input_uncached_tokens=uncached,
        cache_read_tokens=read,
        cache_write_tokens=write,
        output_tokens=out,
    )
    if uncached is not None and uncached < 0:
        result["input_uncached_tokens"] = None
    if result.get("reasoning_tokens") is not None and out is not None:
        result["output_non_reasoning_tokens"] = (
            out - result["reasoning_tokens"] if out >= result["reasoning_tokens"] else None
        )
    native_total = n("total_tokens" if provider == "openai" else "total_token_count")
    result["total_tokens"] = native_total if native_total is not None else _sum(inp, out)
    return result


def category_cost(
    provider: str, model: str, usage: dict, raw: dict, context: dict | None = None
) -> dict:
    """Price disjoint categories only when the catalog covers the actual context."""
    catalog = load_pricing_data()
    models = catalog.get(provider, {})
    tariff = models.get(model, {})
    context = context or {}
    unsupported = []
    if not tariff:
        unsupported.append("model_tariff_not_catalogued")
    tier = context.get("service_tier") or raw.get("service_tier")
    if tier not in (None, "auto", "default", "standard", "STANDARD", "on_demand", "ON_DEMAND"):
        unsupported.append("unsupported_service_tier")
    count = usage.get("input_tokens")
    threshold = tariff.get(
        "context_limit",
        (
            200000
            if provider == "google"
            else (
                100000
                if provider == "anthropic" and "haiku-5-5" in model
                else 272000 if provider == "openai" else 200000
            )
        ),
    )
    if count is not None and count > threshold:
        unsupported.append("unsupported_context_band")
    if (
        provider == "google"
        and context.get("location") not in (None, "global")
        and not model.startswith("gemini-2")
    ):
        unsupported.append("unsupported_regional_pricing")
    if (
        context.get("tools")
        or raw.get("server_tool_use")
        and any((raw.get("server_tool_use") or {}).values())
    ):
        unsupported.append("tool_charges_not_covered")
    if context.get("inference_geo") not in (None, "global"):
        unsupported.append("unsupported_inference_geo")
    for key in ("prompt_tokens_details", "candidates_tokens_details", "cache_tokens_details"):
        for item in raw.get(key) or []:
            modality = str(item.get("modality", "")).upper()
            if modality and modality != "TEXT" and item.get("token_count", 0):
                unsupported.append("unsupported_modality")
    input_rate, output_rate = tariff.get("input_cost_per_million"), tariff.get(
        "output_cost_per_million"
    )
    rates = {
        "input_uncached_tokens": input_rate,
        "output_tokens": output_rate,
        "cache_read_tokens": tariff.get("cached_input_cost_per_million"),
    }
    if provider == "anthropic" and input_rate is not None:
        modifiers = models.get("_pricing_modifiers", {})
        multipliers = modifiers.get("prompt_caching_multipliers", {})
        multiplier = modifiers.get("cache_read_multiplier_overrides", {}).get(
            model, multipliers.get("read")
        )
        rates["cache_read_tokens"] = input_rate * multiplier if multiplier is not None else None
        for ttl in ("5m", "1h"):
            factor = multipliers.get("write_" + ttl)
            rates["cache_write_" + ttl + "_tokens"] = (
                input_rate * factor if factor is not None else None
            )
    for ttl in ("30m", "12h"):
        rates["cache_write_" + ttl + "_tokens"] = tariff.get(
            "cache_write_" + ttl + "_cost_per_million"
        )
    keys = ["input_uncached_tokens", "cache_read_tokens", "output_tokens"]
    writes = usage.get("cache_write_tokens")
    if writes:
        subkeys = [k for k in rates if k.startswith("cache_write_") and usage.get(k) is not None]
        if subkeys and sum(usage[k] for k in subkeys) == writes:
            keys.extend(subkeys)
        else:
            keys.append("cache_write_tokens")
    elif provider != "ollama":
        keys.append("cache_write_tokens")
    lines: list[dict[str, Any]] = []
    for key in keys:
        tokens, rate = usage.get(key), rates.get(key)
        known = tokens == 0 or tokens is not None and rate is not None and not unsupported
        cost = (
            0.0
            if tokens == 0
            else (
                tokens * rate / 1_000_000
                if known and tokens is not None and rate is not None
                else None
            )
        )
        lines.append({"category": key, "tokens": tokens, "rate_per_million": rate, "cost": cost})
    reasons = unsupported + [
        "missing_usage_or_rate:" + x["category"] for x in lines if x["cost"] is None
    ]
    native_total = usage.get("total_tokens")
    counted_total = _sum(usage.get("input_tokens"), usage.get("output_tokens"))
    if native_total is not None and counted_total is not None and native_total != counted_total:
        reasons.append("unallocated_provider_tokens")
    known_cost = sum(x["cost"] or 0.0 for x in lines)
    complete = not reasons
    return {
        "currency": "USD",
        "scope": "recorded_token_categories",
        "complete": complete,
        "total": known_cost if complete else None,
        "known_subtotal": known_cost,
        "lines": lines,
        "unknown_reasons": sorted(set(reasons)),
        "tariff_model": model,
        "requested_model": model,
        "provider_model": context.get("provider_model"),
        "tariff_selection": "requested_model_exact_catalog_entry",
        "catalog_date": catalog.get("metadata", {}).get("updated_at"),
        "tariff_date": tariff.get("last_updated"),
        "catalog_sha256": hashlib.sha256(
            json.dumps(catalog, sort_keys=True, default=str).encode()
        ).hexdigest(),
        "sources": catalog.get("metadata", {}).get("sources", []),
        "context": context,
    }


def provider_accounting(provider: str, model: str, sdk_usage: Any, **context) -> dict:
    raw = native_usage(sdk_usage)
    breakdown = normalize_usage(provider, raw)
    cost = category_cost(provider, model, breakdown, raw, context)
    return {
        "provider_usage": raw,
        "usage_breakdown": breakdown,
        "cost_breakdown": cost,
        "prompt_tokens": breakdown.get("input_tokens"),
        "completion_tokens": breakdown.get("output_tokens"),
        "tokens_used": breakdown.get("total_tokens"),
        "cost": cost["total"],
        "known_cost": cost["known_subtotal"],
        "cost_basis": {
            "kind": "category_rate_estimate" if cost["complete"] else "unavailable",
            "rate_source": "model",
            **(
                {
                    "reason": (
                        "missing_pricing"
                        if "model_tariff_not_catalogued" in cost["unknown_reasons"]
                        else (
                            "missing_usage"
                            if any(line["tokens"] is None for line in cost["lines"])
                            else "unsupported_pricing"
                        )
                    )
                }
                if not cost["complete"]
                else {}
            ),
            "currency": "USD",
            "tariff_model": model,
            "complete": cost["complete"],
            "catalog_sha256": cost["catalog_sha256"],
        },
    }


@dataclass
class CategoryTotals:
    """Coverage-aware category totals shared by Record and usage spectator."""

    calls: int = 0
    tokens: dict = field(default_factory=dict)
    costs: dict = field(default_factory=dict)

    def add(self, usage):
        self.calls += 1
        for target, values in (
            (self.tokens, (usage.get("usage_breakdown") or {}).items()),
            (
                self.costs,
                (
                    (x["category"], x.get("cost"))
                    for x in (usage.get("cost_breakdown") or {}).get("lines", [])
                ),
            ),
        ):
            for key, value in values:
                item = target.setdefault(key, {"known_subtotal": 0, "reported_calls": 0})
                if (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and math.isfinite(value)
                    and value >= 0
                ):
                    item["known_subtotal"] += value
                    item["reported_calls"] += 1

    def summary(self):
        return {
            kind: {
                key: {
                    **value,
                    "total_calls": self.calls,
                    "complete": value["reported_calls"] == self.calls,
                }
                for key, value in entries.items()
            }
            for kind, entries in (("tokens", self.tokens), ("costs_usd", self.costs))
        }
