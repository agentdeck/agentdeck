"""Versioned, offline public-price estimates; never provider invoices.

Quantities are disjoint billing meters. Adapters normalize native provider usage
before calling this module. Prices in the catalog are USD per declared quantity.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

import yaml


def number(value: Any, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError(f"{label} must be a finite nonnegative number")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid {label}") from exc
    if not result.is_finite() or result < 0:
        raise ValueError(f"{label} must be finite and nonnegative")
    return result


def validate_catalog(data: Mapping[str, Any]) -> None:
    if (
        not isinstance(data, Mapping)
        or data.get("schema_version") != 2
        or not isinstance(data.get("models"), dict)
    ):
        raise ValueError("Expected pricing catalog schema 2")
    if not isinstance(data.get("version"), str) or not isinstance(data.get("observed_at"), str):
        raise ValueError("Pricing catalog requires version and observation date")
    date.fromisoformat(data["observed_at"])
    for key, model in data["models"].items():
        if not isinstance(key, str) or not isinstance(model, Mapping):
            raise ValueError("Pricing models must be named mappings")
        if (
            not isinstance(model.get("sources"), list)
            or not model["sources"]
            or not all(isinstance(source, str) and source for source in model["sources"])
        ):
            raise ValueError(f"Missing pricing sources: {key}")
        offers = model.get("offers", [])
        if not isinstance(offers, list):
            raise ValueError(f"Pricing offers must be a list: {key}")
        for offer in offers:
            if not isinstance(offer, Mapping):
                raise ValueError(f"Pricing offer must be a mapping: {key}")
            for field in ("endpoint", "tier", "region", "from", "prices"):
                if field not in offer:
                    raise ValueError(f"Missing {field}: {key}")
            if not all(
                isinstance(offer[field], str) and offer[field]
                for field in ("endpoint", "tier", "region", "from")
            ):
                raise ValueError(f"Pricing offer dimensions must be nonempty strings: {key}")
            if offer.get("until") is not None and not isinstance(offer["until"], str):
                raise ValueError(f"Pricing interval end must be an ISO date: {key}")
            if not isinstance(offer["prices"], Mapping):
                raise ValueError(f"Pricing meters must be a mapping: {key}")
            start = date.fromisoformat(offer["from"])
            if offer.get("until") and date.fromisoformat(offer["until"]) <= start:
                raise ValueError(f"Invalid date interval: {key}")
            lower = number(offer.get("context_gt", 0), "context_gt")
            if "context_lte" in offer and number(offer["context_lte"], "context_lte") <= lower:
                raise ValueError(f"Invalid context interval: {key}")
            for meter, price in offer["prices"].items():
                if not isinstance(meter, str) or not isinstance(price, Mapping):
                    raise ValueError(f"Pricing meter must be a named mapping: {key}")
                if "usd" not in price or "per" not in price:
                    raise ValueError(
                        f"Pricing meter requires amount and denominator: {key}/{meter}"
                    )
                number(price["usd"], f"{key}/{meter}")
                number(price.get("minimum", 0), "minimum quantity")
                if "increment" in price and number(price["increment"], "billing increment") == 0:
                    raise ValueError("Billing increment must be positive")
                if number(price["per"], "price denominator") == 0:
                    raise ValueError("Price denominator must be positive")
            credit = number(offer.get("credit_fraction", 0), "credit fraction")
            if credit > 1:
                raise ValueError("Credit fraction exceeds one")
    aliases = data.get("aliases", {})
    if not isinstance(aliases, Mapping):
        raise ValueError("Pricing aliases must be a mapping")
    for alias, target in aliases.items():
        if not isinstance(alias, str) or not isinstance(target, str):
            raise ValueError("Pricing aliases must map exact model names")
        if alias in data["models"] or target not in data["models"]:
            raise ValueError(f"Invalid exact alias {alias}")


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    path = Path(__file__).parents[1] / "config" / "pricing-rules.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    validate_catalog(data)
    return data


def catalog_identity(data: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def estimate_cost(
    provider: str,
    model: str,
    usage: Mapping[str, Any],
    *,
    endpoint: str | None = None,
    service_tier: str = "standard",
    region: str = "global",
    context_tokens: int | None = None,
    price_date: str | None = None,
    variant: str = "default",
    credit_eligible: bool = False,
    allowances: Mapping[str, Mapping[str, Any]] | None = None,
    agreement: Mapping[str, Any] | None = None,
    unresolved: list[str] | None = None,
    catalog: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Price actual disjoint meters, with explicit context and completeness.

    ``input_tokens`` is ordinary (not cached/written) input. Context size defaults
    to the sum of all input/cache meters. Reasoning is already in output_tokens.
    Storage, requests, images and seconds must be provided as their own meters.
    A custom agreement is explicit caller/operator authority, never inferred from
    request count. The returned amount excludes taxes and unreported charges.
    """
    data = catalog if catalog is not None else load_catalog()
    if catalog is not None:
        validate_catalog(data)
    quantities = {k: number(v, k) for k, v in usage.items()}
    for key, value in quantities.items():
        if key.endswith("_tokens") and value != value.to_integral_value():
            raise ValueError(f"Fractional token count: {key}")
    if not isinstance(credit_eligible, bool):
        raise ValueError("credit_eligible must be boolean")
    context_sum = sum(
        (
            v
            for k, v in quantities.items()
            if k.endswith("input_tokens") or k.startswith("cache_write")
        ),
        Decimal(0),
    )
    context_size = (
        number(context_tokens, "context_tokens") if context_tokens is not None else context_sum
    )
    if context_size < context_sum or context_size != context_size.to_integral_value():
        raise ValueError("Context size cannot be fractional or smaller than billed input")
    day = date.fromisoformat(price_date) if price_date else date.today()
    endpoint = endpoint or ("vertex" if provider == "google" else "direct")
    tier = (
        {"default": "standard", "priority": "fast"}.get(service_tier, service_tier)
        if provider == "openai"
        else service_tier
    )
    key = f"{provider}/{model}"
    resolved = data.get("aliases", {}).get(key, key)
    entry = data["models"].get(resolved)
    problems = list(unresolved or [])
    result: dict[str, Any] = {
        "status": "unknown",
        "total_usd": None,
        "known_subtotal_usd": 0.0,
        "currency": "USD",
        "basis": "public_list_estimate_not_invoice",
        "provider": provider,
        "requested_model": model,
        "resolved_model": resolved,
        "endpoint": endpoint,
        "service_tier": tier,
        "region": region,
        "context_tokens": int(context_size),
        "price_date": str(day),
        "catalog_version": data["version"],
        "catalog_sha256": catalog_identity(data),
        "observed_at": data["observed_at"],
        "sources": entry.get("sources", []) if entry else [],
        "line_items": [],
        "unresolved": problems,
    }
    if not entry:
        problems.append("No verified price for this exact model or documented alias")
        return result
    offers = []
    for offer in entry.get("offers", []):
        if offer["endpoint"] != endpoint or offer["tier"] != tier:
            continue
        if offer["region"] not in (region, "any") or offer.get("variant", "default") != variant:
            continue
        if day < date.fromisoformat(offer["from"]) or (
            offer.get("until") and day >= date.fromisoformat(offer["until"])
        ):
            continue
        if "context_gt" in offer and context_size <= number(offer["context_gt"], "context_gt"):
            continue
        if "context_lte" in offer and context_size > number(offer["context_lte"], "context_lte"):
            continue
        offers.append(offer)
    if len(offers) != 1:
        problems.append(
            "No applicable price rule" if not offers else "Ambiguous overlapping price rules"
        )
        return result
    offer = offers[0]
    result["rule"] = {k: v for k, v in offer.items() if k != "prices"}
    prices = dict(offer["prices"])
    if agreement is not None:
        if not agreement.get("id") or not agreement.get("source") or not agreement.get("prices"):
            raise ValueError("Negotiated rates require agreement id, source and explicit prices")
        if (
            agreement.get("provider") != provider
            or agreement.get("model") != model
            or agreement.get("endpoint") != endpoint
        ):
            raise ValueError("Agreement does not cover this provider/model/endpoint")
        if not agreement.get("from") or not agreement.get("until"):
            raise ValueError("Agreement requires an explicit validity interval")
        if (
            not date.fromisoformat(agreement["from"])
            <= day
            < date.fromisoformat(agreement["until"])
        ):
            raise ValueError("Agreement outside its validity interval")
        if any(
            agreement.get(k) != v
            for k, v in (("service_tier", tier), ("region", region), ("variant", variant))
        ):
            raise ValueError("Agreement does not cover this tier/region/variant")
        prices.update(agreement["prices"])
        result["agreement"] = dict(agreement)
    subtotal = Decimal(0)
    credit_base = Decimal(0)
    recognized = 0
    for meter, quantity in quantities.items():
        if meter not in prices:
            if quantity:
                problems.append(f"No price for meter {meter}")
            continue
        recognized += 1
        rate = number(prices[meter]["usd"], "unit price")
        unit = number(prices[meter]["per"], "unit quantity")
        if not unit:
            raise ValueError("Unit quantity must be positive")
        billable = quantity
        if quantity:
            billable = max(quantity, number(prices[meter].get("minimum", 0), "minimum quantity"))
            if "increment" in prices[meter]:
                increment = number(prices[meter]["increment"], "billing increment")
                if not increment:
                    raise ValueError("Billing increment must be positive")
                billable = (billable / increment).to_integral_value(
                    rounding=ROUND_CEILING
                ) * increment
        allowance = (allowances or {}).get(meter)
        if allowance is not None:
            if (
                not allowance.get("scope")
                or not allowance.get("period")
                or not allowance.get("source")
            ):
                raise ValueError("Allowance requires scope, period and source")
            remaining = number(allowance["remaining"], "remaining allowance")
            billable = max(Decimal(0), billable - remaining)
        amount = billable * rate / unit
        subtotal += amount
        if meter in offer.get("credit_meters", []):
            credit_base += amount
        result["line_items"].append(
            {
                "meter": meter,
                "quantity": str(quantity),
                "billable_quantity": str(billable),
                "unit_usd": str(rate),
                "per": str(unit),
                "amount_usd": str(amount),
                **({"allowance": dict(allowance)} if allowance is not None else {}),
            }
        )
    if not recognized:
        problems.append("No billable quantities supplied")
    # A promised credit is separate from gross metering; eligibility is explicit.
    credit = (
        credit_base * number(offer.get("credit_fraction", 0), "credit")
        if credit_eligible
        else Decimal(0)
    )
    result["gross_subtotal_usd"] = float(subtotal)
    result["eligible_credit_usd"] = float(credit)
    result["known_subtotal_usd"] = float(subtotal - credit)
    if not all(
        math.isfinite(result[key])
        for key in ("gross_subtotal_usd", "eligible_credit_usd", "known_subtotal_usd")
    ):
        raise ValueError("Cost estimate exceeds finite JSON numeric range")
    result["status"] = "partial" if problems and recognized else "unknown" if problems else "known"
    if not problems:
        result["total_usd"] = float(subtotal - credit)
    return result
