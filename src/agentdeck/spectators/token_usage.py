"""Token usage and cost tracking spectator for AgentDeck."""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from typing import Any, Dict, List, Optional

from ..utils.usage import CategoryTotals
from ..core.base.spectator import Spectator
from ..core.types import Event, EventContext, MatchResult
from ..core.usage import UsageAccumulator


class TokenUsageTracker(Spectator):
    """
    Tracks LLM API token usage and costs across matches.

    Per SPEC-SPECTATOR v1.0.0:
    - HC1-HC4: Duck-typed handlers, read-only, quick completion
    - SS1-SS4: Resets state per batch, tolerates missing context
    - EI1-EI3: Error-safe, no execution mutations
    - LO1: Uses logger for structured output

    Extracts usage data from `interaction.usage_info` in GAMEPLAY events and
    top-level `usage_info` in lifecycle events.
    Compatible with Player implementations that include API usage metadata.

    Usage:
        tracker = TokenUsageTracker()
        deck.play(game, players, matches=10, spectators=[tracker])
        print(tracker.get_summary())  # Total tokens, cost breakdown
    """

    def __init__(self, *, logger: Any = None) -> None:
        """Initialize token usage tracker."""
        super().__init__(logger=logger)

        # Per-batch tracking (reset in on_batch_start per SS3)
        self.total_prompt_tokens: Optional[int] = 0
        self.total_completion_tokens: Optional[int] = 0
        self.total_tokens: Optional[int] = 0
        self.total_cost: Optional[float] = 0.0
        self.known_total_cost: float = 0.0
        self.category_totals = CategoryTotals()
        self.cost_status_counts: Dict[str, int] = defaultdict(int)
        self.total_calls: int = 0

        # Per-player tracking
        self.player_tokens: Dict[str, Dict[str, Optional[int]]] = defaultdict(
            lambda: {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0}
        )
        self.player_costs: Dict[str, Optional[float]] = defaultdict(float)
        self.player_known_costs: Dict[str, float] = defaultdict(float)

        # Per-model tracking
        self.model_usage: Dict[str, Dict[str, Any]] = defaultdict(
            lambda: {"calls": 0, "tokens": 0, "cost": 0.0, "known_cost": 0.0}
        )
        self.reasoning_reported_tokens: int = 0
        self.reasoning_reported_calls: int = 0
        self.reasoning_by_provider_model: Dict[str, Dict[str, Any]] = {}
        self._seen_call_ids: set[tuple[Any, ...]] = set()
        self.accounting = UsageAccumulator()

    def on_batch_start(
        self,
        batch_id: str,
        game,
        players,
        matches: int,
        context: Optional[EventContext] = None,
        **kwargs: Any,
    ) -> None:
        """Reset state for new batch. Per SS3: explicit state reset."""
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.total_tokens = 0
        self.total_cost = 0.0
        self.known_total_cost = 0.0
        self.category_totals = CategoryTotals()
        self.total_calls = 0
        self.cost_status_counts.clear()
        self.player_tokens.clear()
        self.player_costs.clear()
        self.player_known_costs.clear()
        self.model_usage.clear()
        self.reasoning_reported_tokens = 0
        self.reasoning_reported_calls = 0
        self.reasoning_by_provider_model.clear()
        self._seen_call_ids.clear()
        self.accounting = UsageAccumulator()

    def _normalize_usage(self, usage: Any) -> Optional[Dict[str, Any]]:
        """Normalize provider usage metadata into tracker counters."""
        if not isinstance(usage, dict) or not usage:
            return None

        prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
        completion_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
        total = usage.get("tokens")
        if total is None:
            total = usage.get("total_tokens")
        if total is None and prompt_tokens is not None and completion_tokens is not None:
            total = prompt_tokens + completion_tokens

        cost = usage.get("cost")
        for name, value in (
            ("prompt_tokens", prompt_tokens),
            ("completion_tokens", completion_tokens),
            ("total_tokens", total),
            ("cost", cost),
        ):
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float) if name == "cost" else int)
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValueError(f"Invalid numeric usage field: {name}")
        reasoning_usage = self._normalize_reasoning_usage(usage.get("reasoning_usage"))
        for name in ("model", "provider_model", "provider", "call_id"):
            if usage.get(name) is not None and not isinstance(usage[name], str):
                raise ValueError(f"Invalid usage identity field: {name}")
        estimate = usage.get("cost_estimate")
        cost_status = (
            estimate.get("status", "unknown") if isinstance(estimate, dict) else "legacy_unverified"
        )

        normalized = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total,
            "cost": cost,
            "cost_status": cost_status,
            "model": usage.get("model") or usage.get("provider_model") or "unknown",
            "provider": usage.get("provider") or "unknown",
            "provider_model": usage.get("provider_model"),
            "call_id": usage.get("call_id"),
        }
        if reasoning_usage is not None:
            normalized["reasoning_usage"] = reasoning_usage
        for key in ("usage_breakdown", "cost_breakdown"):
            if isinstance(usage.get(key), dict):
                normalized[key] = usage[key]
        known = (usage.get("cost_breakdown") or {}).get("known_subtotal")
        if (
            isinstance(known, (int, float))
            and not isinstance(known, bool)
            and math.isfinite(known)
            and known >= 0
        ):
            normalized["known_cost"] = known
        return normalized

    @staticmethod
    def _sum_known(left, right):
        """An incomplete total remains unknown even when later quantities are known."""
        return left + right if left is not None and right is not None else None

    @staticmethod
    def _format_count(value):
        return f"{value:,}" if value is not None else "unknown"

    @staticmethod
    def _format_cost(value):
        return f"${value:.4f}" if value is not None else "unknown"

    def _warn(self, message: str) -> None:
        logger = self.logger if self.logger is not None else logging.getLogger(__name__)
        logger.warning(message)

    @staticmethod
    def _normalize_reasoning_usage(usage: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(usage, dict):
            return None
        tokens = usage.get("tokens")
        kind = usage.get("kind")
        source = usage.get("source")
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            return None
        if kind not in {"thinking", "reasoning"}:
            return None
        if not isinstance(source, str) or not source:
            return None
        return {"tokens": tokens, "kind": kind, "source": source}

    def _extract_usage(self, event_type: str, data: Any) -> Optional[Dict[str, Any]]:
        """Extract usage from canonical lifecycle or gameplay event payloads."""
        if not isinstance(data, dict):
            return None

        if event_type == "gameplay":
            interaction = data.get("interaction")
            source = interaction if isinstance(interaction, dict) else {}
        else:
            source = data
        normalized = self._normalize_usage(source.get("usage_info"))
        provider_call = source.get("provider_call")
        uncertain_attempt = isinstance(provider_call, dict) and any(
            isinstance(attempt, dict)
            and attempt.get("outcome") == "failed"
            and attempt.get("sdk_request") is not None
            for attempt in provider_call.get("attempts", [])
        )
        if normalized is None and uncertain_attempt:
            assert isinstance(provider_call, dict)
            request = provider_call.get("sdk_request") or {}
            normalized = self._normalize_usage(
                {
                    "call_id": provider_call.get("call_id"),
                    "provider": request.get("sdk"),
                    "model": (request.get("arguments") or {}).get("model"),
                }
            )
        if normalized is not None:
            normalized["uncertain_attempt"] = uncertain_attempt
        return normalized

    def _track_usage(self, event_type: str, data: Any, *, match_id=None) -> None:
        """Track an observed call once across event and terminal metadata."""
        try:
            if not isinstance(data, dict):
                return
            player = data.get("player")
            if not player:
                return
            if not isinstance(player, str):
                raise ValueError("Usage player identity must be a string")

            usage = self._extract_usage(getattr(event_type, "value", event_type), data)
            self.accounting.observe(data, match_id=match_id)
            if not usage:
                return

            call_id = (
                (match_id, str(player), usage.get("call_id")) if usage.get("call_id") else None
            )
            if call_id and call_id in self._seen_call_ids:
                return
            if call_id:
                self._seen_call_ids.add(call_id)

            prompt_tokens = usage["prompt_tokens"]
            completion_tokens = usage["completion_tokens"]
            total = usage["total_tokens"]
            self.category_totals.add(usage)
            cost = usage["cost"]
            complete_cost = None if usage.get("uncertain_attempt") else cost
            model = usage["model"]

            self.total_prompt_tokens = self._sum_known(self.total_prompt_tokens, prompt_tokens)
            self.total_completion_tokens = self._sum_known(
                self.total_completion_tokens, completion_tokens
            )
            self.total_tokens = self._sum_known(self.total_tokens, total)
            self.total_cost = self._sum_known(self.total_cost, complete_cost)
            self.known_total_cost += usage.get("known_cost", cost) or 0.0
            self.total_calls += 1
            self.cost_status_counts[usage["cost_status"]] += 1

            for field, value in (
                ("prompt_tokens", prompt_tokens),
                ("completion_tokens", completion_tokens),
                ("total_tokens", total),
            ):
                self.player_tokens[player][field] = self._sum_known(
                    self.player_tokens[player][field], value
                )
            self.player_tokens[player]["calls"] = int(self.player_tokens[player]["calls"] or 0) + 1
            self.player_costs[player] = self._sum_known(self.player_costs[player], complete_cost)
            self.player_known_costs[player] += usage.get("known_cost", cost) or 0.0

            self.model_usage[model]["calls"] += 1
            self.model_usage[model]["tokens"] = self._sum_known(
                self.model_usage[model]["tokens"], total
            )
            self.model_usage[model]["cost"] = self._sum_known(
                self.model_usage[model]["cost"], complete_cost
            )
            self.model_usage[model]["known_cost"] += usage.get("known_cost", cost) or 0.0

            provider = str(usage["provider"])
            provider_model = str(usage.get("provider_model") or model)
            group_key = f"{provider}/{provider_model}"
            group = self.reasoning_by_provider_model.setdefault(
                group_key,
                {
                    "provider": provider,
                    "model": provider_model,
                    "reported_tokens": 0,
                    "reported_calls": 0,
                    "total_calls": 0,
                    "kinds": set(),
                    "sources": set(),
                },
            )
            group["total_calls"] += 1
            reasoning_usage = usage.get("reasoning_usage")
            if isinstance(reasoning_usage, dict):
                tokens = reasoning_usage["tokens"]
                self.reasoning_reported_tokens += tokens
                self.reasoning_reported_calls += 1
                group["reported_tokens"] += tokens
                group["reported_calls"] += 1
                group["kinds"].add(reasoning_usage["kind"])
                group["sources"].add(reasoning_usage["source"])
        except Exception as exc:
            self._warn(f"Token usage observation failed: {exc}")

    def on_gameplay(self, event: Event) -> None:
        """Track gameplay token usage from current and replayed event payloads."""
        self._track_usage(event.type, event.data, match_id=(event.context or {}).get("match_id"))

    def on_player_handshake_complete(self, event: Event) -> None:
        """Track handshake token usage."""
        self._track_usage(event.type, event.data, match_id=(event.context or {}).get("match_id"))

    def on_player_handshake_abort(self, event: Event) -> None:
        """Track rejected handshake token usage."""
        self._track_usage(event.type, event.data, match_id=(event.context or {}).get("match_id"))

    def on_player_action_parse_failed(self, event: Event) -> None:
        """Track failed parse calls when usage metadata is available."""
        self._track_usage(event.type, event.data, match_id=(event.context or {}).get("match_id"))

    def on_player_conclusion(self, event: Event) -> None:
        """Track conclusion/reflection token usage."""
        self._track_usage(event.type, event.data, match_id=(event.context or {}).get("match_id"))

    def on_match_end(self, result: MatchResult, context: Optional[EventContext] = None) -> None:
        """Retain terminal billing uncertainty without fabricating usage or calls."""
        metadata = result.metadata or {}
        failed = metadata.get("failed_provider_response")
        if isinstance(failed, dict) and isinstance(failed.get("provider_call"), dict):
            self._track_usage(
                "match_end",
                {**failed, "player": failed["provider_call"].get("player")},
                match_id=(context or {}).get("match_id") or metadata.get("match_id"),
            )
        if "cost" in metadata and metadata["cost"] is None:
            self.total_cost = None
        player_costs = metadata.get("player_costs")
        if isinstance(player_costs, dict):
            for player, cost in player_costs.items():
                if cost is None and player in self.player_tokens:
                    self.player_costs[player] = None

    def on_batch_end(
        self,
        batch_id: str,
        results: List[MatchResult],
        context: Optional[EventContext] = None,
        **kwargs: Any,
    ) -> None:
        """Log batch token usage summary. Per EI2: avoid raising in cleanup."""
        try:
            coverage = self.get_summary()["coverage"]
            if coverage["calls"]["observed"] == 0 and self.total_cost is not None:
                return  # No calls or terminal billing uncertainty observed.

            if self.logger and hasattr(self.logger, "info"):
                self.logger.info(
                    f"\n{'='*60}\n" f"Token Usage Summary (Batch {batch_id[:8]})\n" f"{'='*60}"
                )
                self.logger.info(
                    f"Observed logical API calls: {coverage['calls']['observed']} | "
                    f"Reported token subtotal: {coverage['tokens']['total_tokens']['known_subtotal']:,} | "
                    f"Token coverage complete: {coverage['tokens']['total_tokens']['complete']} | "
                    f"Recorded cost subtotal: ${coverage['cost']['known_subtotal_usd']:.4f} | "
                    f"Cost coverage: {coverage['cost']['status']} (public estimate, not invoice)"
                )
                self.logger.info(
                    f"Total Cost: {self._format_cost(coverage['cost']['total_usd'])} "
                    "(public estimate, not invoice)"
                )

                if self.player_tokens:
                    self.logger.info(
                        f"\n{'-'*60}\nPer-Player legacy subtotals (not certified totals):"
                    )
                    for player, stats in sorted(self.player_tokens.items()):
                        cost = self.player_costs[player]
                        self.logger.info(
                            f"  {player}: {stats['calls']} calls | "
                            f"{self._format_count(stats['total_tokens'])} tokens | {self._format_cost(cost)}"
                        )

                if self.model_usage:
                    self.logger.info(
                        f"\n{'-'*60}\nPer-Model legacy subtotals (not certified totals):"
                    )
                    for model, stats in sorted(self.model_usage.items()):
                        self.logger.info(
                            f"  {model}: {stats['calls']} calls | "
                            f"{self._format_count(stats['tokens'])} tokens | {self._format_cost(stats['cost'])}"
                        )

                self.logger.info(f"{'='*60}\n")
        except Exception as exc:
            self._warn(f"Token usage summary failed: {exc}")

    def get_summary(self) -> Dict[str, Any]:
        """
        Get structured summary of token usage.

        Returns:
            Dictionary with total, per-player, and per-model usage stats.
        """
        summary = {
            "categories": self.category_totals.summary(),
            "total": {
                "calls": self.total_calls,
                "prompt_tokens": self.total_prompt_tokens,
                "completion_tokens": self.total_completion_tokens,
                "total_tokens": self.total_tokens,
                "cost": self.total_cost,
                "known_cost": self.known_total_cost,
            },
            "per_player": {
                player: {
                    "calls": stats["calls"],
                    "prompt_tokens": stats["prompt_tokens"],
                    "completion_tokens": stats["completion_tokens"],
                    "total_tokens": stats["total_tokens"],
                    "cost": (
                        self.player_costs[player] if self.player_costs[player] is not None else None
                    ),
                    "known_cost": self.player_known_costs[player],
                }
                for player, stats in self.player_tokens.items()
            },
            "per_model": {
                model: {
                    "calls": stats["calls"],
                    "tokens": stats["tokens"],
                    "cost": stats["cost"],
                    "known_cost": stats["known_cost"],
                }
                for model, stats in self.model_usage.items()
            },
        }
        summary["coverage"] = self.accounting.summary()
        if self.total_cost is None and summary["coverage"]["cost"]["complete"]:
            # Terminal facts can report uncertainty without a surviving call
            # projection. Do not fabricate calls or certify zero consumption.
            summary["coverage"] = self.accounting.summary(complete=False)
        summary["cost_coverage"] = summary["coverage"]["cost"]
        summary["total"]["calls"] = summary["coverage"]["calls"]["observed"]
        if self.reasoning_reported_calls:
            summary["reasoning_usage"] = {
                "reported_tokens": self.reasoning_reported_tokens,
                "reported_calls": self.reasoning_reported_calls,
                "total_calls": self.total_calls,
                "coverage_complete": self.reasoning_reported_calls == self.total_calls,
                "by_provider_model": {
                    key: {
                        "provider": group["provider"],
                        "model": group["model"],
                        "reported_tokens": group["reported_tokens"],
                        "reported_calls": group["reported_calls"],
                        "total_calls": group["total_calls"],
                        "coverage_complete": group["reported_calls"] == group["total_calls"],
                        "kinds": sorted(group["kinds"]),
                        "sources": sorted(group["sources"]),
                    }
                    for key, group in sorted(self.reasoning_by_provider_model.items())
                },
            }
        return summary

    def get_average_cost_per_match(self, num_matches: int) -> Optional[float]:
        """Calculate average cost per match."""
        if self.total_cost is None:
            return None
        return self.total_cost / num_matches if num_matches > 0 else 0.0
