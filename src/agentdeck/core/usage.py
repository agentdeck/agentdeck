"""Shared accounting projections; independent of Recorder/spectator lifecycles."""

from __future__ import annotations

import copy
import math
from collections import Counter
from collections.abc import Mapping
from typing import Any


def count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def amount(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def token_counts(input_tokens=None, output_tokens=None, total_tokens=None, *, basis="reported"):
    inp, out, total = count(input_tokens), count(output_tokens), count(total_tokens)
    if total is None and inp is not None and out is not None:
        total = inp + out
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": total, "basis": basis}


def _observation_copy(value: Any) -> Any:
    """Copy both live JSON observations and recursively frozen Research inputs."""
    if isinstance(value, Mapping):
        return {key: _observation_copy(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_observation_copy(item) for item in value]
    return copy.deepcopy(value)


class UsageAccumulator:
    """Deduplicate canonical calls, while preserving unknown retry consumption."""

    def __init__(self):
        self.calls: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.anonymous = 0

    def observe(self, data: Any, *, match_id=None) -> None:
        if not isinstance(data, Mapping):
            return
        for container in (data, data.get("interaction"), data.get("metadata")):
            if not isinstance(container, Mapping):
                continue
            call = container.get("provider_call")
            usage = container.get("usage_info")
            if not isinstance(call, Mapping) and not isinstance(usage, Mapping):
                continue
            call, usage = dict(call or {}), dict(usage or {})
            # Empty/non-provider usage from local players is not an external call.
            if not call and not usage:
                continue
            call_id = call.get("call_id") or usage.get("call_id")
            player = call.get("player") or data.get("player") or usage.get("player")
            key: tuple[Any, ...] = (call.get("match_id") or match_id, str(player), call_id)
            if not call_id:
                self.anonymous += 1
                key = (*key, self.anonymous)
            response = call.get("sdk_response")
            response = response if isinstance(response, Mapping) else {}
            entry: dict[str, Any] = {
                "usage": _observation_copy(usage),
                "response": _observation_copy(response),
                "attempts": _observation_copy(call.get("attempts") or []),
                "identified": bool(call_id),
                "player": str(player),
            }
            old = self.calls.get(key)
            if old is None or len(entry["attempts"]) >= len(old["attempts"]):
                self.calls[key] = entry
            return

    def summary(self, *, complete=True) -> dict:
        counters: dict[str, dict[str, Any]] = {
            name: {"known_subtotal": 0, "reported_calls": 0, "estimated_calls": 0}
            for name in ("input_tokens", "output_tokens", "total_tokens")
        }
        statuses: Counter = Counter()
        subtotal = 0.0
        unknown_attempts = 0
        attempts_observed = 0
        attempts_complete = True
        for entry in self.calls.values():
            usage, response = entry["usage"], entry["response"]
            quantities = usage.get("token_counts") or response.get("usage", {}).get("token_counts")
            if not isinstance(quantities, Mapping):
                # Old native code can fabricate numeric zeros; absence of the new
                # observation contract is not evidence that those zeros were reported.
                quantities = {}
            for name, counter in counters.items():
                value = count(quantities.get(name))
                if value is not None:
                    if quantities.get("basis") == "reported":
                        counter["reported_calls"] += 1
                        counter["known_subtotal"] += value
                    elif quantities.get("basis") == "estimated":
                        counter["estimated_calls"] += 1
            estimate = usage.get("cost_estimate") or response.get("cost_estimate")
            estimate = estimate if isinstance(estimate, Mapping) else {}
            status = estimate.get("status", "legacy_unverified")
            part = amount(estimate.get("known_subtotal_usd"))
            total = amount(estimate.get("total_usd"))
            if status == "known" and (total is None or part is None or total != part):
                status = "unknown"
            statuses[str(status)] += 1
            subtotal += part or 0.0
            attempts = entry["attempts"]
            attempts_complete &= bool(attempts)
            for attempt in attempts:
                if attempt.get("sdk_request") is not None:
                    attempts_observed += 1
                    if attempt.get("outcome") != "completed":
                        unknown_attempts += 1
        n = len(self.calls)
        identified = all(c["identified"] for c in self.calls.values())
        closed = bool(complete and identified)
        for counter in counters.values():
            counter["unknown_calls"] = n - counter["reported_calls"] - counter["estimated_calls"]
            counter["complete"] = (
                closed
                and attempts_complete
                and counter["reported_calls"] == n
                and not unknown_attempts
            )
            counter["total"] = counter["known_subtotal"] if counter["complete"] else None
        cost_complete = (
            closed and attempts_complete and statuses.get("known", 0) == n and not unknown_attempts
        )
        return {
            "schema_version": 1,
            "scope": "framework_observed_provider_calls",
            "calls": {
                "unit": "logical_provider_calls",
                "observed": n,
                "identity_complete": identified,
                "stream_complete": bool(complete),
            },
            "attempts": {
                "unit": "sdk_dispatches",
                "observed": attempts_observed,
                "outcome_unknown": unknown_attempts,
                "coverage_complete": closed and attempts_complete,
            },
            "tokens": counters,
            "cost": {
                "status": "known" if cost_complete else ("partial" if subtotal else "unknown"),
                "complete": cost_complete,
                "known_subtotal_usd": subtotal,
                "total_usd": subtotal if cost_complete else None,
                "status_counts": dict(statuses),
                "basis": "public_list_estimate_not_invoice",
            },
        }


def usage_from_events(events, *, match_id=None, complete=True) -> dict:
    accumulator = UsageAccumulator()
    for event in events:
        data = event.get("data", {}) if isinstance(event, Mapping) else event.data
        context = event.get("context", {}) if isinstance(event, Mapping) else event.context
        accumulator.observe(data, match_id=(context or {}).get("match_id") or match_id)
    return accumulator.summary(complete=complete)


def match_identity(result):
    declared = result.metadata.get("match_id")
    if declared:
        return declared
    identities = {(event.context or {}).get("match_id") for event in result.events}
    identities.discard(None)
    return next(iter(identities)) if len(identities) == 1 else None


def record_coverage(record: Mapping) -> dict:
    summary = record.get("api_usage_summary") or {}
    coverage = summary.get("coverage")
    if isinstance(coverage, Mapping) and coverage.get("schema_version") == 1:
        return _observation_copy(coverage)
    # A historical scalar cannot certify the completeness of any dimension.
    result = UsageAccumulator().summary(complete=False)
    result["cost"]["status_counts"] = {"legacy_unverified": 1}
    return result


def journal_coverage(entries, *, excluded=()) -> dict:
    groups: dict[tuple, list] = {}
    for entry in entries:
        intent = entry.get("intent") or {}
        key = (intent.get("match_id"), str(intent.get("player")), entry.get("call_id"))
        if key not in excluded:
            groups.setdefault(key, []).append(entry)
    accumulator = UsageAccumulator()
    for key, group in groups.items():
        ordered = sorted(group, key=lambda e: e["attempt_index"])
        result = ordered[-1].get("result") or {}
        call = copy.deepcopy(result.get("provider_call") or {})
        call.update(match_id=key[0], player=key[1], call_id=key[2])
        call["attempts"] = [
            {
                "attempt": e["attempt_index"],
                "sdk_request": (e.get("dispatch") or {}).get("sdk_request"),
                "outcome": "completed" if e["state"] == "response_committed" else "unknown",
            }
            for e in ordered
        ]
        accumulator.observe({"provider_call": call, "usage_info": result.get("usage_info")})
    return accumulator.summary(
        complete=all(
            entry.get("state") in {"response_committed", "attempt_failed"}
            for group in groups.values()
            for entry in group
        )
    )


def combine_coverage(values) -> dict:
    result = UsageAccumulator().summary()
    statuses: Counter = Counter()
    for value in values:
        result["calls"]["observed"] += value["calls"]["observed"]
        for flag in ("identity_complete", "stream_complete"):
            result["calls"][flag] &= value["calls"][flag]
        for key in ("observed", "outcome_unknown"):
            result["attempts"][key] += value["attempts"][key]
        result["attempts"]["coverage_complete"] &= value["attempts"]["coverage_complete"]
        for name, counter in result["tokens"].items():
            for key in ("known_subtotal", "reported_calls", "estimated_calls", "unknown_calls"):
                counter[key] += value["tokens"][name][key]
            counter["complete"] &= value["tokens"][name]["complete"]
            counter["total"] = counter["known_subtotal"] if counter["complete"] else None
        result["cost"]["known_subtotal_usd"] += value["cost"]["known_subtotal_usd"]
        result["cost"]["complete"] &= value["cost"]["complete"]
        statuses.update(value["cost"]["status_counts"])
    cost = result["cost"]
    cost["total_usd"] = cost["known_subtotal_usd"] if cost["complete"] else None
    cost["status"] = (
        "known" if cost["complete"] else ("partial" if cost["known_subtotal_usd"] else "unknown")
    )
    cost["status_counts"] = dict(statuses)
    return result
