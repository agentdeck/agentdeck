"""Normalize SDK usage into disjoint billing meters without SDK dependencies."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
import yaml

from .rate_card import estimate_cost, load_catalog, number


def field(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)


def _count(obj: Any, key: str, *, required: bool = False) -> int:
    value = field(obj, key)
    if value is None:
        if required:
            raise ValueError(f"Missing usage.{key}")
        return 0
    n = number(value, key)
    if n != n.to_integral_value():
        raise ValueError(f"Fractional usage.{key}")
    return int(n)


def _modality_counts(details: Any) -> dict[str, int]:
    result: dict[str, int] = {}
    for item in details or []:
        mod = field(item, "modality")
        mod = str(field(mod, "value", mod)).lower()
        if mod == "modality_unspecified":
            mod = "text"
        if mod not in {"text", "image", "audio", "video"}:
            raise ValueError("Unrecognized usage modality")
        result[mod] = result.get(mod, 0) + _count(item, "token_count", required=True)
    return result


def estimate_provider_cost(
    provider: str,
    model: str,
    usage: Any,
    *,
    request: Mapping[str, Any] | None = None,
    service_tier: str | None = None,
    region: str = "global",
    endpoint: str | None = None,
    text_only: bool = True,
    **options: Any,
) -> dict[str, Any]:
    """Actual SDK usage; never estimates tokens from characters or adds thinking twice.

    A native Player passes its actual returned tier (when present) and submitted
    request. ``auto`` without a returned tier is unresolved, not standard pricing.
    Errors in accounting must not turn a successful, paid response into a retry.
    """
    request = request or {}
    meters: dict[str, int] = {}
    problems: list[str] = []
    context = None
    tier = service_tier or request.get("service_tier") or "standard"
    tier = str(field(tier, "value", tier))
    if provider == "google":
        tier = {
            "ON_DEMAND": "standard",
            "ON_DEMAND_PRIORITY": "priority",
            "ON_DEMAND_FLEX": "flex",
            "unspecified": "standard",
        }.get(tier, tier)
    if provider == "anthropic":
        tier = {"standard_only": "standard"}.get(tier, tier)
        speed = field(usage, "speed") or request.get("speed")
        if speed == "fast" and model != "claude-opus-4-6":
            tier = "fast" if tier in ("standard", "priority") else "unsupported-fast-" + tier
    if tier == "auto":
        problems.append("Provider did not report the selected service tier")
    try:
        if provider == "openai":
            inp = _count(usage, "input_tokens", required=True)
            out = _count(usage, "output_tokens", required=True)
            details = field(usage, "input_tokens_details")
            cached = _count(details, "cached_tokens")
            writes = _count(details, "cache_write_tokens")
            if cached + writes > inp:
                raise ValueError("Cached plus written input exceeds total input")
            context = inp
            meters.update(cached_input_tokens=cached, cache_write_tokens=writes, output_tokens=out)
            catalog = load_catalog()
            key = f"openai/{model}"
            entry = catalog["models"].get(catalog.get("aliases", {}).get(key, key), {})
            write_priced = any("cache_write_tokens" in o["prices"] for o in entry.get("offers", []))
            if field(details, "cached_tokens") is None or (
                write_priced and field(details, "cache_write_tokens") is None
            ):
                meters["unclassified_input_tokens"] = inp - cached - writes
                problems.append("Input/cache billing breakdown is missing")
            else:
                meters["input_tokens"] = inp - cached - writes
            if not text_only:
                problems.append("OpenAI multimodal usage requires disjoint modality counters")
            # Tools may incur separate charges. Do not call this token subtotal a full bill.
            if request.get("tools"):
                problems.append("Tool charges, search content and storage require separate meters")
        elif provider == "anthropic":
            inp = _count(usage, "input_tokens", required=True)
            out = _count(usage, "output_tokens", required=True)
            cached = _count(usage, "cache_read_input_tokens")
            writes = _count(usage, "cache_creation_input_tokens")
            detail = field(usage, "cache_creation")
            five = _count(detail, "ephemeral_5m_input_tokens")
            hour = _count(detail, "ephemeral_1h_input_tokens")
            meters.update(input_tokens=inp, output_tokens=out, cached_input_tokens=cached)
            if five + hour == writes:
                meters.update(cache_write_5m_tokens=five, cache_write_1h_tokens=hour)
            elif detail is not None:
                raise ValueError("Cache write TTL counts do not sum to cache creation tokens")
            else:
                meters["unclassified_cache_write_tokens"] = writes
                problems.append("Cache creation lacks 5m/1h usage breakdown")
            context = inp + cached + writes
            if request.get("tools"):
                problems.append("Server tool/runtime charges require separate meters")
        elif provider == "google":
            inp = _count(usage, "prompt_token_count", required=True)
            tool = _count(usage, "tool_use_prompt_token_count")
            out = _count(usage, "candidates_token_count")
            thoughts = _count(usage, "thoughts_token_count")
            cached = _count(usage, "cached_content_token_count")
            if cached > inp:
                raise ValueError("Cached tokens exceed total prompt")
            context = inp + tool
            inputs = _modality_counts(field(usage, "prompt_tokens_details"))
            caches = _modality_counts(field(usage, "cache_tokens_details"))
            outputs = _modality_counts(
                field(usage, "candidates_tokens_details") or field(usage, "response_tokens_details")
            )
            if inputs and sum(inputs.values()) != inp:
                raise ValueError("Prompt modality counts do not sum to prompt tokens")
            if not inputs:
                if not text_only:
                    raise ValueError("Multimodal prompt usage lacks modality counters")
                inputs = {"text": inp}
            if not caches and cached:
                if len(inputs) != 1:
                    raise ValueError("Mixed-modality cache lacks modality counters")
                caches = {next(iter(inputs)): cached}
            if sum(caches.values()) != cached:
                raise ValueError("Cache modality counts do not sum to cached tokens")
            for mod in inputs.keys() | caches.keys():
                normal = inputs.get(mod, 0) - caches.get(mod, 0)
                if normal < 0:
                    raise ValueError("Modality cache exceeds its input")
                prefix = "" if mod == "text" else mod + "_"
                meters[prefix + "input_tokens"] = normal
                meters["cached_" + prefix + "input_tokens"] = caches.get(mod, 0)
            if tool:
                detail = _modality_counts(field(usage, "tool_use_prompt_tokens_details"))
                if not detail and text_only:
                    detail = {"text": tool}
                if sum(detail.values()) != tool:
                    raise ValueError("Tool prompt tokens lack matching modality counts")
                for mod, n in detail.items():
                    key = "input_tokens" if mod == "text" else mod + "_input_tokens"
                    meters[key] = meters.get(key, 0) + n
            if outputs and sum(outputs.values()) != out:
                raise ValueError("Candidate modality counts do not sum to candidate tokens")
            if not outputs:
                if not text_only and out:
                    raise ValueError("Multimodal output lacks modality counters")
                outputs = {"text": out}
            for mod, n in outputs.items():
                meters["output_tokens" if mod == "text" else mod + "_output_tokens"] = n
            meters["output_tokens"] = meters.get("output_tokens", 0) + thoughts
            if (
                field(usage, "candidates_token_count") is None
                and field(usage, "thoughts_token_count") is None
            ):
                problems.append("Provider did not report output usage")
            if request.get("tools") or request.get("cached_content"):
                problems.append("Tool charges or cache storage require separate meters")
        else:
            raise ValueError("Unsupported native usage normalizer")
        result = estimate_cost(
            provider,
            model,
            meters,
            endpoint=endpoint,
            service_tier=tier,
            region=region,
            context_tokens=context,
            unresolved=problems,
            **options,
        )
    except (ValueError, TypeError, KeyError, OSError, yaml.YAMLError) as exc:
        # The model has already responded. A broken price catalog must never
        # trigger a fresh paid inference through LLMPlayer's retry loop.
        try:
            result = estimate_cost(
                provider,
                model,
                {},
                endpoint=endpoint,
                service_tier=tier,
                region=region,
                unresolved=[f"Unusable billing usage: {exc}"],
                **options,
            )
        except (ValueError, TypeError, KeyError, OSError, yaml.YAMLError):
            result = {
                "status": "unknown",
                "total_usd": None,
                "known_subtotal_usd": 0.0,
                "currency": "USD",
                "provider": provider,
                "requested_model": model,
                "catalog_sha256": None,
                "sources": [],
                "line_items": [],
                "unresolved": ["Pricing catalog unavailable or invalid"],
                "basis": "public_list_estimate_not_invoice",
            }
    result["usage_source"] = "provider_response"
    result["normalized_usage"] = meters
    return result
