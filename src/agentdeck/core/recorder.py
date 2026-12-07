"""Match recorder for AgentDeck framework."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Optional, Protocol, Union, cast

from ..utils.usage import CategoryTotals
from ..utils.outcome import has_team_result_scope, summarize_team_outcomes
from .session import SessionContext
from ._durable_json import read_json_projection, replace_projection_file
from .types import Event, EventContext, MatchResult
from .usage import UsageAccumulator, combine_coverage, match_identity, usage_from_events

logger = logging.getLogger(__name__)


class RecorderCollector(Protocol):
    """Extension hook for attaching additional recorder metrics."""

    def on_match_start(
        self, match_id: str, metadata: Dict[str, Any]
    ) -> None:  # pragma: no cover - protocol
        ...

    def on_gameplay(self, event: Event) -> None:  # pragma: no cover - protocol
        ...

    def on_match_end(self) -> Dict[str, Any]:  # pragma: no cover - protocol
        ...


def known_usage_cost(usage: Dict[str, Any]) -> float:
    """Known cost for this response only, including partially priced categories."""
    breakdown = usage.get("cost_breakdown")
    if isinstance(breakdown, dict):
        subtotal = breakdown.get("known_subtotal")
        if (
            isinstance(subtotal, (int, float))
            and not isinstance(subtotal, bool)
            and math.isfinite(subtotal)
            and subtotal >= 0
        ):
            return float(subtotal)
    return float(usage.get("cost") or 0.0)


def known_usage_tokens(usage: Dict[str, Any]) -> int:
    """Known token consumption without counting subdivisions such as cache twice."""
    if usage.get("tokens") is not None:
        return int(usage["tokens"])
    return int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)


@dataclass
class APIUsageTracker:
    """Accumulates API usage statistics for a single match."""

    category_totals: CategoryTotals = field(default_factory=CategoryTotals)
    seen_call_ids: set = field(default_factory=set)
    total_calls: int = 0
    total_tokens: Optional[int] = 0
    known_total_tokens: int = 0
    total_prompt_tokens: Optional[int] = 0
    total_completion_tokens: Optional[int] = 0
    total_cost: Optional[float] = 0.0
    known_total_cost: float = 0.0
    total_latency_ms: Optional[float] = 0.0
    models_used: Dict[str, int] = field(default_factory=dict)
    reasoning_reported_tokens: int = 0
    reasoning_reported_calls: int = 0
    reasoning_by_provider_model: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def record(self, usage: Dict[str, Any]) -> None:
        # Validation must complete before any aggregate is mutated. The same
        # normalizer also handles direct internal tracker callers.
        normalized = Recorder._normalize_usage_payload(usage)
        if normalized is None:
            return
        usage = normalized
        identity = usage.get("call_id")
        if identity and identity in self.seen_call_ids:
            return
        if identity:
            self.seen_call_ids.add(identity)
        self.category_totals.add(usage)
        self.total_calls += 1
        self.known_total_tokens += known_usage_tokens(usage)
        for field_name, key in (
            ("total_tokens", "tokens"),
            ("total_prompt_tokens", "prompt_tokens"),
            ("total_completion_tokens", "completion_tokens"),
            ("total_cost", "cost"),
            ("total_latency_ms", "latency_ms"),
        ):
            previous, value = getattr(self, field_name), usage.get(key)
            setattr(
                self,
                field_name,
                previous + value if previous is not None and value is not None else None,
            )
        self.known_total_cost += usage.get("known_cost", usage.get("cost")) or 0.0
        model = usage.get("model", "unknown")
        self.models_used[model] = self.models_used.get(model, 0) + 1

        provider = str(usage.get("provider") or "unknown")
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

    def record_payload(self, data: Any) -> None:
        try:
            usage = Recorder._extract_usage_payload(data)
            if usage:
                self.record(usage)
        except (TypeError, ValueError, OverflowError) as exc:
            logger.warning("Recorder skipped invalid usage aggregation: %s", exc)

    def summary(self) -> Dict[str, Any]:
        if self.total_calls == 0:
            return {}
        result: Dict[str, Any] = {
            "total_calls": self.total_calls,
            "total_tokens": self.total_tokens,
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_completion_tokens": self.total_completion_tokens,
            "total_cost": self.total_cost,
            "known_total_cost": self.known_total_cost,
            "average_latency_ms": (
                round(self.total_latency_ms / self.total_calls, 1)
                if self.total_latency_ms is not None
                else None
            ),
            "total_latency_ms": (
                round(self.total_latency_ms, 1) if self.total_latency_ms is not None else None
            ),
            "models_used": dict(self.models_used),
        }
        if self.total_tokens is None:
            result["known_total_tokens"] = self.known_total_tokens
        if self.category_totals.tokens or self.category_totals.costs:
            result["categories"] = self.category_totals.summary()
        if self.reasoning_reported_calls:
            result["reasoning_usage"] = {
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
        return result


@dataclass
class MatchRecording:
    """In-memory structure representing a match recording."""

    match_id: str
    game_name: str
    players: List[str]
    schema_version: str
    metadata: Dict[str, Any]
    events: List[Dict[str, Any]] = field(default_factory=list)
    usage: APIUsageTracker = field(default_factory=APIUsageTracker)
    collector_results: Dict[str, Any] = field(default_factory=dict)
    winner: Optional[str] = None
    final_state: Dict[str, Any] = field(default_factory=dict)
    seed: Optional[int] = None
    accounting: UsageAccumulator = field(default_factory=UsageAccumulator)

    def to_dict(self) -> Dict[str, Any]:
        metadata = copy.deepcopy(self.metadata)
        metadata.setdefault("players", list(self.players))
        metadata.setdefault("game", self.game_name)
        metadata.setdefault("match_id", self.match_id)
        if self.winner is not None:
            metadata.setdefault("winner", self.winner)
        if self.seed is not None:
            metadata.setdefault("seed", self.seed)

        started_at = metadata.get("started_at")
        ended_at = metadata.get("ended_at")
        duration_seconds = metadata.get("duration_seconds")

        match_metadata = metadata.get("match")
        if isinstance(match_metadata, dict):
            if started_at is None:
                started_at = match_metadata.get("started_at")
            if ended_at is None:
                ended_at = match_metadata.get("ended_at")
            if duration_seconds is None:
                duration_seconds = match_metadata.get("duration_seconds")
            if duration_seconds is None:
                duration_seconds = match_metadata.get("duration")

        payload: Dict[str, Any] = {
            "schema_version": self.schema_version,
            "schema_type": "match",
            "match_id": self.match_id,
            "game": self.game_name,
            "players": list(self.players),
            "winner": self.winner,
            "final_state": copy.deepcopy(self.final_state),
            "seed": self.seed,
            "events": copy.deepcopy(self.events),
            "metadata": metadata,
            "batch_id": metadata.get("batch_id"),
            "started_at": started_at,
            "ended_at": ended_at,
            "duration_seconds": duration_seconds,
        }
        summary = self.usage.summary()
        coverage = self.accounting.summary(
            complete=ended_at is not None
            and metadata.get("recording_delivery", {}).get("status") != "incomplete"
        )
        # Preserve the historical usage-bearing response count. Coverage names
        # all observed logical calls and dispatch attempts separately.
        summary.setdefault("total_calls", 0)
        summary["coverage"] = coverage
        payload["api_usage_summary"] = summary
        metadata.setdefault("match", {})["usage_coverage"] = copy.deepcopy(coverage)
        metadata["match"].setdefault("cost_status", coverage["cost"]["status"])
        if self.collector_results:
            payload["collector_data"] = copy.deepcopy(self.collector_results)
        return payload


@dataclass
class BatchRecording:
    """Aggregated batch metadata."""

    batch_id: str
    schema_version: str
    metadata: Dict[str, Any]
    match_refs: List[Dict[str, Any]] = field(default_factory=list)
    match_attempts: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        payload_metadata = copy.deepcopy(self.metadata)
        payload_metadata.setdefault("batch_id", self.batch_id)

        return {
            "schema_version": self.schema_version,
            "schema_type": "batch",
            "batch_id": self.batch_id,
            "match_refs": copy.deepcopy(self.match_refs),
            "match_attempts": copy.deepcopy(self.match_attempts),
            "metadata": payload_metadata,
        }


class Recorder:
    """Records match data for persistence and replay.

    Responds to event callbacks via duck typing (``on_*`` methods).
    """

    SCHEMA_VERSION = "2.0"
    BATCH_SCHEMA_VERSION = "1.0"  # SPEC-RECORDER SV1: batch schema remains 1.0

    def __init__(
        self,
        output_dir: str = "agentdeck_records",
        *,
        session: Optional[SessionContext] = None,
        collectors: Optional[List[RecorderCollector]] = None,
        schema_version: str = SCHEMA_VERSION,
    ) -> None:
        self.session = session
        self.schema_version = schema_version
        self.collectors = collectors or []

        base_dir = session.record_directory if session else output_dir
        self.output_dir = base_dir
        os.makedirs(self.output_dir, exist_ok=True)

        self.current_match: Optional[MatchRecording] = None
        self.current_match_path: Optional[str] = None
        self.current_match_id: Optional[str] = None
        self.current_batch: Optional[BatchRecording] = None
        self.batch_match_ids: List[str] = []
        self._delivery_errors: List[Dict[str, Any]] = []

        # Pre-match event buffer (handshake events arrive before MATCH_START)
        self._pending_events: List[Dict[str, Any]] = []
        self._recording_rejected = False
        self._rejected_batch_id: Optional[str] = None

    def _record_delivery_error(self, phase, context, error):
        self._delivery_errors.append(
            {
                "batch_id": context.get("batch_id"),
                "match_id": context.get("match_id"),
                "component": type(self).__name__,
                "phase": phase,
                "error_type": type(error).__name__,
                "message": str(error)[:500],
            }
        )
        if self.current_match and context.get("match_id") == self.current_match.match_id:
            self.current_match.metadata["recording_delivery"] = {
                "status": "incomplete",
                "basis": "observed_required_handler_failure",
            }

    def delivery_health(self, results, batch_id):
        """Observed terminal delivery, independently of the in-memory results."""
        errors = [copy.deepcopy(e) for e in self._delivery_errors if e["batch_id"] == batch_id]
        delivered = 0
        for result in results:
            match_id = match_identity(result)
            path = Path(self.output_dir) / f"{match_id}.json"
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload.get("match_id") != match_id or not payload.get("ended_at"):
                    raise ValueError("Match Record is not a terminal delivery for this identity")
                delivered += 1
            except (OSError, ValueError) as exc:
                errors.append(
                    {
                        "match_id": match_id,
                        "phase": "verify_terminal_record",
                        "error_type": type(exc).__name__,
                        "message": str(exc)[:500],
                    }
                )
        batch_path = Path(self.output_dir) / f"batch_{batch_id}.json"
        try:
            batch = read_json_projection(batch_path)
            if len(batch.get("match_refs", [])) != len(results):
                raise ValueError("Batch references do not cover returned results")
            if batch.get("metadata", {}).get("lifecycle") is not None:
                inspection = self.inspect_batch(batch_path)
                if inspection["status"] != "closed" or any(
                    ref["state"] != "fixed_available" for ref in inspection["references"]
                ):
                    raise ValueError("Batch closure or terminal reference integrity unavailable")
        except (OSError, ValueError) as exc:
            errors.append(
                {
                    "phase": "verify_batch_record",
                    "error_type": type(exc).__name__,
                    "message": str(exc)[:500],
                }
            )
        return {
            "status": "incomplete" if errors else "complete",
            "batch_id": batch_id,
            "expected_records": len(results),
            "terminal_records": delivered,
            "diagnostic_count": len(errors),
            "diagnostics": errors[:20],
            "basis": "observed_handlers_and_terminal_files_not_future_retention",
        }

    # ------------------------------------------------------------------
    # Lifecycle helpers
    # ------------------------------------------------------------------
    def bind_session(self, session: SessionContext) -> None:
        """Attach a session context after initialization."""
        self.session = session
        self.output_dir = session.record_directory
        os.makedirs(self.output_dir, exist_ok=True)

    @staticmethod
    def _normalize_usage_payload(payload: Any) -> Optional[Dict[str, Any]]:
        """Normalize usage metadata across lifecycle and gameplay payload shapes."""
        if not isinstance(payload, dict) or not payload:
            return None

        prompt_tokens = payload.get("prompt_tokens", payload.get("input_tokens"))
        completion_tokens = payload.get("completion_tokens", payload.get("output_tokens"))
        total_tokens = payload.get("tokens")
        if total_tokens is None:
            total_tokens = payload.get("total_tokens")

        for name, value in (
            ("prompt_tokens", prompt_tokens),
            ("completion_tokens", completion_tokens),
            ("tokens", total_tokens),
            ("cost", payload.get("cost")),
            ("latency_ms", payload.get("latency_ms")),
        ):
            numeric_type = (int, float) if name in {"cost", "latency_ms"} else int
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, numeric_type)
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValueError(f"Invalid usage field: {name}")
        for name in ("model", "provider", "provider_model", "call_id"):
            if payload.get(name) is not None and not isinstance(payload[name], str):
                raise ValueError(f"Invalid usage identity field: {name}")

        if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
            total_tokens = prompt_tokens + completion_tokens

        cost = payload.get("cost")
        reasoning_usage = Recorder._normalize_reasoning_usage(payload.get("reasoning_usage"))
        if payload.get("reasoning_usage") is not None and reasoning_usage is None:
            raise ValueError("Invalid usage field: reasoning_usage")

        normalized = {
            "call_id": payload.get("call_id"),
            "tokens": total_tokens,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost": cost,
            "latency_ms": payload.get("latency_ms"),
            "model": payload.get("model") or payload.get("provider_model") or "unknown",
            "provider": payload.get("provider") or "unknown",
            "provider_model": payload.get("provider_model"),
        }
        for key in ("call_id", "usage_breakdown", "cost_breakdown", "provider_usage"):
            if key in payload:
                normalized[key] = copy.deepcopy(payload[key])
        normalized["known_cost"] = known_usage_cost(payload)
        if reasoning_usage is not None:
            normalized["reasoning_usage"] = reasoning_usage
        return normalized

    @staticmethod
    def _normalize_reasoning_usage(payload: Any) -> Optional[Dict[str, Any]]:
        """Validate the optional provider-reported reasoning/thinking breakdown."""
        if not isinstance(payload, dict):
            return None
        tokens = payload.get("tokens")
        kind = payload.get("kind")
        source = payload.get("source")
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            return None
        if kind not in {"reasoning", "thinking"}:
            return None
        if not isinstance(source, str) or not source:
            return None
        return {"tokens": tokens, "kind": kind, "source": source}

    @classmethod
    def _extract_usage_payload(cls, data: Any) -> Optional[Dict[str, Any]]:
        """Extract usage metadata from canonical event payloads."""
        if not isinstance(data, dict):
            return None

        interaction = data.get("interaction")
        metadata = data.get("metadata")

        candidates = [
            interaction.get("usage_info") if isinstance(interaction, dict) else None,
            data.get("usage_info"),  # lifecycle events
            metadata.get("usage_info") if isinstance(metadata, dict) else None,
        ]

        for candidate in candidates:
            normalized = cls._normalize_usage_payload(candidate)
            if normalized:
                return normalized
        return None

    def _record_usage_from_payload(self, data: Any) -> None:
        """Accumulate API usage into the current match summary when available."""
        if self._recording_rejected or not self.current_match:
            return
        self.current_match.accounting.observe(data, match_id=self.current_match.match_id)
        self.current_match.usage.record_payload(data)

    @staticmethod
    def _sanitize_gameplay_state_for_recording(state: Any) -> Any:
        """
        Remove engine-internal runtime keys from recorded gameplay state snapshots.

        We keep gameplay artifacts focused on game-domain state. Runtime mechanics
        internals (e.g. _turn_count, _first_player_idx) remain available elsewhere
        in metadata/final_state when needed for reproducibility.
        """
        if not isinstance(state, dict):
            return copy.deepcopy(state)
        return {
            key: copy.deepcopy(value)
            for key, value in state.items()
            if not (isinstance(key, str) and key.startswith("_"))
        }

    # ------------------------------------------------------------------
    # Event handlers (duck-typed)
    # ------------------------------------------------------------------
    def on_batch_start(
        self,
        batch_id: str,
        game,
        players,
        matches: int,
        context: Optional[EventContext] = None,
        **kwargs: Any,
    ) -> None:
        batch_path = self._recording_path(batch_id, prefix="batch_")
        if os.path.lexists(batch_path):
            self._recording_rejected = True
            self._pending_events.clear()
            self._rejected_batch_id = batch_id
            raise FileExistsError(f"Recording destination already exists: {batch_path}")
        self._rejected_batch_id = None
        self._recording_rejected = False
        self._delivery_errors.clear()
        started_at = self._context_iso_timestamp(context) or datetime.now(timezone.utc).isoformat()
        metadata = {
            "session_id": self._context_value(context, "session_id"),
            "game": game.__class__.__name__,
            "players": [p.name for p in players],
            "matches_planned": matches,
            "started_at": started_at,
            "lifecycle": {
                "schema_version": 1,
                "status": "open",
                "started_at": started_at,
                "ended_at": None,
                "error": None,
                "observation_scope": "recorder_delivered_events; parallel_worker_events_may_be_buffered",
            },
        }
        if self.session is not None:
            metadata["seed"] = self.session.seed
        if kwargs:
            metadata.update(copy.deepcopy(kwargs))
        self.current_batch = BatchRecording(
            batch_id=batch_id,
            schema_version=self.BATCH_SCHEMA_VERSION,
            metadata=metadata,
        )
        self.batch_match_ids = []
        try:
            self._flush_current_batch(overwrite=False)
        except FileExistsError:
            # A competing publisher may win after the preflight existence
            # check. Rejected ownership must also suppress later callbacks.
            self._recording_rejected = True
            self._pending_events.clear()
            self._rejected_batch_id = batch_id
            self.current_batch = None
            raise
        self.current_batch.metadata.update(
            git_info=self._get_git_info(), configuration=self._get_configuration(game, players)
        )
        self._flush_current_batch()

    def on_match_start(
        self,
        game,
        players,
        match_id: Optional[str] = None,
        context: Optional[EventContext] = None,
        **kwargs: Any,  # Accept player ordering fields (seed, player_order, etc.)
    ) -> None:
        if match_id is None:
            match_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        match_path = self._recording_path(match_id)
        try:
            self.preflight_match(match_id)
            if (
                self._context_value(context, "batch_id") == self._rejected_batch_id
                and self._rejected_batch_id is not None
            ):
                raise FileExistsError(f"Recording batch was rejected: {self._rejected_batch_id}")
        except FileExistsError:
            self._recording_rejected = True
            self._pending_events.clear()
            raise
        match_index = len(self.current_batch.match_attempts) if self.current_batch else 0
        batch_id = self._context_value(context, "batch_id")
        if not isinstance(batch_id, str) or not batch_id:
            raise ValueError("Recorder.on_match_start requires context['batch_id']")
        started_at = self._context_iso_timestamp(context) or datetime.now(timezone.utc).isoformat()

        snapshot = kwargs.get("execution_configuration")
        metadata = {
            "started_at": started_at,
            "session_id": self._context_value(context, "session_id"),
            "batch_id": batch_id,
            "context": {
                "start": copy.deepcopy(dict(context or {})),
                "session_id": self._context_value(context, "session_id"),
                "batch_id": batch_id,
                "match_index": match_index,
                "total_matches_in_batch": (
                    self.current_batch.metadata["matches_planned"] if self.current_batch else None
                ),
            },
            "environment": {
                "agentdeck_version": self._get_agentdeck_version(),
                "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
                "git_info": self._get_git_info(),
            },
            "player_configs": (
                copy.deepcopy(snapshot["players"])
                if snapshot is not None
                else self._get_player_configs(players, game)
            ),
            "player_summaries": (
                copy.deepcopy(kwargs["player_summaries"])
                if "player_summaries" in kwargs
                else [
                    (
                        player.get_summary()
                        if hasattr(player, "get_summary")
                        else {"name": player.name}
                    )
                    for player in players
                ]
            ),  # Per SPEC-RECORDER MC3
            "game_config": (
                copy.deepcopy(snapshot["game"])
                if snapshot is not None
                else self._get_game_config(game)
            ),
            "game_version": (
                copy.deepcopy(snapshot["game_version"])
                if snapshot is not None
                else self._get_game_version(game)
            ),
        }
        if snapshot is not None:
            metadata["execution_configuration"] = copy.deepcopy(snapshot)
            preparation = snapshot.get("preparation")
            if preparation is not None:
                metadata.update({key: preparation[key] for key in ("plan_sha256", "run_name")})
        match_metadata = {
            key: copy.deepcopy(value)
            for key, value in kwargs.items()
            if key
            in {
                "seed",
                "player_order",
                "player_order_source",
                "first_player",
                "fairness_policy",
            }
        }
        if match_metadata:
            metadata["match"] = match_metadata

        if "execution_config" in kwargs:
            metadata["execution_config"] = copy.deepcopy(kwargs["execution_config"])

        if self.session:
            metadata.setdefault(
                "session",
                {
                    "session_id": self.session.session_id,
                    "started_at": self.session.started_at,
                    "seed": self.session.seed,
                },
            )

        candidate = MatchRecording(
            match_id=match_id,
            game_name=game.__class__.__name__,
            players=[p.name for p in players],
            schema_version=self.schema_version,
            metadata=metadata,
            seed=kwargs.get("seed"),
        )
        # Publish before activation or collector callbacks. Hard-link publication
        # is atomic and cannot replace a concurrent publisher's destination.
        try:
            self._atomic_write(match_path, candidate.to_dict(), overwrite=False)
        except FileExistsError:
            self._recording_rejected = True
            self._pending_events.clear()
            raise
        self.current_match = candidate
        self.current_match_id = match_id
        self.current_match_path = match_path
        self._recording_rejected = False

        # Flush buffered pre-match events (handshakes) to match recording
        for event_data in self._pending_events:
            self._record_usage_from_payload(event_data.get("data"))
            self.current_match.events.append(event_data)
        self._pending_events.clear()

        for collector in self.collectors:
            if hasattr(collector, "on_match_start"):
                try:
                    collector.on_match_start(match_id, copy.deepcopy(metadata))
                except Exception:
                    logger.exception(
                        "Recorder collector %s failed during on_match_start",
                        type(collector).__name__,
                    )

        # Persist initial match stub
        if self.current_batch:
            self.current_batch.match_attempts.append(
                {
                    "match_id": match_id,
                    "filename": os.path.basename(self.current_match_path),
                    "started_at": started_at,
                    "ended_at": None,
                    "reference_state": "mutable_path",
                }
            )
            self._flush_current_batch()
        self._flush_current_match()

    def on_player_instructed(
        self,
        player: str,
        instructions: str,
        context: Optional[EventContext] = None,
    ) -> None:
        if self._recording_rejected or not self.current_match:
            return
        event_context = cast(EventContext, dict(context) if context else {})
        event = Event(
            type="player_instructed",
            data={"player": player, "instructions": instructions},
            context=event_context,
        )
        event_data = self._serialize_event(event)
        if context:
            event_data["context"] = dict(context)
        elif event_context:
            event_data["context"] = dict(event_context)
        self.current_match.events.append(event_data)
        self._flush_current_match()

    def on_gameplay(self, event: Event) -> None:
        if self._recording_rejected or not self.current_match:
            return

        event_context = cast(EventContext, dict(event.context) if event.context else {})

        turn_payload = copy.deepcopy(event.data)
        if "state_before" in turn_payload:
            turn_payload["state_before"] = self._sanitize_gameplay_state_for_recording(
                turn_payload.get("state_before")
            )
        if "state_after" in turn_payload:
            turn_payload["state_after"] = self._sanitize_gameplay_state_for_recording(
                turn_payload.get("state_after")
            )

        recorded_event = Event(
            type="gameplay",
            data=turn_payload,
            context=event_context,
            timestamp=event.timestamp,
            duration=event.duration,
        )
        event_data = self._serialize_event(recorded_event)
        if event_context:
            event_data["context"] = dict(event_context)

        self.current_match.events.append(event_data)
        self._record_usage_from_payload(event.data)

        for collector in self.collectors:
            if hasattr(collector, "on_gameplay"):
                try:
                    collector.on_gameplay(copy.deepcopy(recorded_event))
                except Exception:
                    logger.exception(
                        "Recorder collector %s failed during on_gameplay", type(collector).__name__
                    )

        self._flush_current_match()

    def on_event(self, event: Event, context: Optional[EventContext] = None):
        if self._recording_rejected or not self.current_match:
            return
        event_data = self._serialize_event(event)
        if context:
            event_data["context"] = dict(context)
        elif event.context:
            event_data["context"] = dict(event.context)
        self.current_match.events.append(event_data)
        self._record_usage_from_payload(event.data)
        self._flush_current_match()

    def on_player_handshake_complete(self, event: Event) -> None:
        """Record PLAYER_HANDSHAKE_COMPLETE exactly as emitted."""
        if self._recording_rejected:
            return
        event_data = self._serialize_event(event)
        if event.context:
            event_data["context"] = dict(event.context)

        event_data["data"]["accepted"] = True

        if self._recording_rejected or not self.current_match:
            # Pre-match: buffer until MATCH_START
            self._pending_events.append(event_data)
        else:
            # Normal path: append to match events
            self.current_match.events.append(event_data)
            self._record_usage_from_payload(event.data)
            self._flush_current_match()

    def on_player_handshake_start(self, event: Event) -> None:
        """
        Record PLAYER_HANDSHAKE_START event with prompt metadata.

        Current live execution opens the Match before handshake, so this event
        is normally flushed immediately. Buffering remains for historical or
        explicitly supplied streams that still deliver it before MATCH_START.
        """
        if self._recording_rejected:
            return
        event_data = self._serialize_event(event)
        if event.context:
            event_data["context"] = dict(event.context)

        if self._recording_rejected or not self.current_match:
            self._pending_events.append(event_data)
        else:
            self.current_match.events.append(event_data)
            self._flush_current_match()

    def on_player_handshake_abort(self, event: Event) -> None:
        """Record PLAYER_HANDSHAKE_ABORT exactly as emitted."""
        if self._recording_rejected:
            return
        event_data = self._serialize_event(event)
        if event.context:
            event_data["context"] = dict(event.context)

        event_data["data"]["accepted"] = False
        event_data["data"]["reason"] = event.data.get("reason", "No reason provided")

        if self._recording_rejected or not self.current_match:
            # Pre-match: buffer until MATCH_START
            self._pending_events.append(event_data)
        else:
            # Normal path: append to match events
            self.current_match.events.append(event_data)
            self._record_usage_from_payload(event.data)
            self._flush_current_match()

    def on_player_action_parse_failed(self, event: Event) -> None:
        """Record action parsing failure exactly as emitted."""
        if self._recording_rejected or not self.current_match:
            return

        event_data = self._serialize_event(event)
        if event.context:
            event_data["context"] = dict(event.context)

        self.current_match.events.append(event_data)
        self._record_usage_from_payload(event.data)

        # Flush immediately to ensure failure is durable
        self._flush_current_match()

    def on_player_conclusion(self, event: Event) -> None:
        """Record PLAYER_CONCLUSION exactly as emitted."""
        if self._recording_rejected or not self.current_match:
            return

        event_data = self._serialize_event(event)
        if event.context:
            event_data["context"] = dict(event.context)

        self.current_match.events.append(event_data)
        self._record_usage_from_payload(event.data)
        self._flush_current_match()

    def on_match_end(self, result: MatchResult, context: Optional[EventContext] = None):
        if self._recording_rejected or not self.current_match:
            return

        self.current_match.winner = result.winner
        self.current_match.final_state = copy.deepcopy(result.final_state)
        self.current_match.seed = result.seed
        if result.metadata:
            self._record_usage_from_payload(result.metadata.get("failed_provider_response"))
            if "cost" in result.metadata and result.metadata["cost"] is None:
                # A dispatched attempt may have no returned usage. Its uncertain
                # charge prevents labeling the known response subtotal as total.
                self.current_match.usage.total_cost = None
            self.current_match.metadata.setdefault("match", {}).update(
                copy.deepcopy(result.metadata)
            )
            # Keep player_summaries cost fields aligned with finalized per-match costs.
            player_costs = result.metadata.get("player_costs")
            player_known_costs = result.metadata.get("player_known_costs")
            summaries = self.current_match.metadata.get("player_summaries")
            if isinstance(player_costs, dict) and isinstance(summaries, list):
                for summary in summaries:
                    if not isinstance(summary, dict):
                        continue
                    player_name = summary.get("name")
                    if not isinstance(player_name, str):
                        continue
                    if player_name in player_costs:
                        try:
                            cost = player_costs[player_name]
                            summary["total_cost"] = float(cost) if cost is not None else None
                            if (
                                isinstance(player_known_costs, dict)
                                and player_name in player_known_costs
                            ):
                                summary["known_total_cost"] = float(player_known_costs[player_name])
                        except (TypeError, ValueError):
                            continue

        match_metadata = self.current_match.metadata.get("match", {})
        if not isinstance(match_metadata, dict):
            match_metadata = {}

        started_at = match_metadata.get("started_at") or self.current_match.metadata.get(
            "started_at"
        )
        ended_at = (
            match_metadata.get("ended_at")
            or self._context_iso_timestamp(context)
            or datetime.now(timezone.utc).isoformat()
        )
        duration_seconds = match_metadata.get("duration_seconds")
        if duration_seconds is None:
            duration_seconds = match_metadata.get("duration")

        if duration_seconds is None and isinstance(started_at, str) and isinstance(ended_at, str):
            try:
                start_dt = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
                end_dt = datetime.fromisoformat(ended_at.replace("Z", "+00:00"))
                duration_seconds = max(0.0, (end_dt - start_dt).total_seconds())
            except ValueError:
                duration_seconds = None

        self.current_match.metadata["started_at"] = started_at
        self.current_match.metadata["ended_at"] = ended_at
        if duration_seconds is not None:
            self.current_match.metadata["duration_seconds"] = duration_seconds

        if context:
            self.current_match.metadata.setdefault("context", {})["end"] = dict(context)

        collector_payload: Dict[str, Any] = {}
        collector_counts: Dict[str, int] = {}
        for collector in self.collectors:
            if hasattr(collector, "on_match_end"):
                try:
                    payload = collector.on_match_end()
                    if payload is not None and not isinstance(payload, dict):
                        raise TypeError("Collector results must be a dict or None")
                    json.dumps(payload, allow_nan=False)
                except Exception:
                    logger.exception(
                        "Recorder collector %s failed during on_match_end", type(collector).__name__
                    )
                    continue
                if payload:
                    # Enumerate duplicate class names to prevent key collisions
                    class_name = collector.__class__.__name__
                    count = collector_counts.get(class_name, 0)
                    collector_counts[class_name] = count + 1

                    key = class_name if count == 0 else f"{class_name}_{count}"
                    collector_payload[key] = payload
        if collector_payload:
            self.current_match.collector_results = collector_payload

        self._flush_current_match()

        if self.current_batch:
            match_metadata = self.current_match.metadata.get("match", {})
            if not isinstance(match_metadata, dict):
                match_metadata = {}

            match_started_at = match_metadata.get("started_at") or self.current_match.metadata.get(
                "started_at"
            )
            match_ended_at = match_metadata.get("ended_at") or self.current_match.metadata.get(
                "ended_at"
            )
            match_duration_seconds = match_metadata.get("duration_seconds")
            if match_duration_seconds is None:
                match_duration_seconds = match_metadata.get("duration")
            if match_duration_seconds is None:
                match_duration_seconds = self.current_match.metadata.get("duration_seconds")
            if (
                match_duration_seconds is None
                and isinstance(match_started_at, str)
                and isinstance(match_ended_at, str)
            ):
                try:
                    start_dt = datetime.fromisoformat(match_started_at.replace("Z", "+00:00"))
                    end_dt = datetime.fromisoformat(match_ended_at.replace("Z", "+00:00"))
                    match_duration_seconds = max(0.0, (end_dt - start_dt).total_seconds())
                except ValueError:
                    match_duration_seconds = None

            # Derive ended_at only when duration is known and ended_at missing.
            if (
                not match_ended_at
                and match_duration_seconds is not None
                and isinstance(match_started_at, str)
            ):
                try:
                    start_dt = datetime.fromisoformat(match_started_at.replace("Z", "+00:00"))
                    end_dt = start_dt + timedelta(seconds=float(match_duration_seconds))
                    match_ended_at = end_dt.isoformat()
                except ValueError:
                    pass

            # Use actual turn count from match metadata if available
            # Fallback: count gameplay events (for old recordings or incomplete metadata)
            actual_turns = match_metadata.get("turns")
            if actual_turns is None:
                # Fallback path: old recordings may lack metadata.match.turns
                actual_turns = len(
                    [e for e in self.current_match.events if e["type"] == "gameplay"]
                )

            assert self.current_match_path is not None
            record_bytes = Path(self.current_match_path).read_bytes()
            match_ref = {
                "match_id": self.current_match.match_id,
                "filename": os.path.basename(self.current_match_path),
                "record_sha256": hashlib.sha256(record_bytes).hexdigest(),
                "size_bytes": len(record_bytes),
                "reference_state": "fixed",
                "winner": result.winner,
                "outcome": result.metadata.get("outcome"),
                "truncated_by_max_turns": result.metadata.get("truncated_by_max_turns", False),
                "abort_reason": result.metadata.get("abort_reason"),
                "usage_coverage": self.current_match.to_dict()["api_usage_summary"]["coverage"],
                "turns": actual_turns,
                "started_at": match_started_at,
                "ended_at": match_ended_at,
                "duration_seconds": match_duration_seconds,
                "player_summaries": self.current_match.metadata.get(
                    "player_summaries", []
                ),  # Per SPEC-RECORDER batch provenance
            }
            if "team_outcomes" in result.metadata:
                match_ref["team_outcomes"] = result.team_outcomes

            # Preserve per-player and aggregate cost facts in the batch summary.
            if "player_costs" in match_metadata:
                match_ref["player_costs"] = match_metadata["player_costs"]
            for key in ("cost", "known_cost_usd", "player_known_costs"):
                if key in match_metadata:
                    match_ref[key] = copy.deepcopy(match_metadata[key])
            if "duration" in match_metadata:
                match_ref["duration"] = match_metadata["duration"]

            self.current_batch.match_refs.append(match_ref)
            self.batch_match_ids.append(self.current_match.match_id)
            for attempt in self.current_batch.match_attempts:
                if attempt["match_id"] == self.current_match.match_id:
                    attempt.update(
                        ended_at=match_ended_at,
                        reference_state="fixed",
                        record_sha256=match_ref["record_sha256"],
                        size_bytes=match_ref["size_bytes"],
                    )
            self._flush_current_batch()

        self.current_match = None
        self.current_match_path = None
        self.current_match_id = None

        # Defensive: clear buffer to prevent cross-match leaks
        self._pending_events.clear()

    def on_batch_end(
        self,
        batch_id: str,
        results: List[MatchResult],
        context: Optional[EventContext] = None,
        **kwargs: Any,  # Accept T3 metadata (matches_completed, duration, seeds_used, etc.)
    ):
        if batch_id == self._rejected_batch_id or not self.current_batch:
            return
        batch_path = self._recording_path(batch_id, prefix="batch_")
        if batch_id != self.current_batch.batch_id:
            raise ValueError("Ending batch ID does not match the open recording batch")

        self.current_batch.metadata["ended_at"] = (
            self._context_iso_timestamp(context) or datetime.now(timezone.utc).isoformat()
        )
        self.current_batch.metadata["matches_completed"] = len(results)
        self.current_batch.metadata.setdefault("lifecycle", {"schema_version": 1}).update(
            status="closed",
            ended_at=self.current_batch.metadata["ended_at"],
            error=kwargs.get("error"),
            execution_status="failed" if kwargs.get("error") is not None else "returned",
        )
        self.current_batch.metadata["statistics"] = self._calculate_batch_statistics(results)
        coverages = [ref["usage_coverage"] for ref in self.current_batch.match_refs]
        recorded_ids = {ref["match_id"] for ref in self.current_batch.match_refs}
        for result in results:
            if match_identity(result) not in recorded_ids:
                # A returned in-memory result is useful, but no corresponding
                # durable Record exists. Never certify an empty/partial batch.
                coverages.append(usage_from_events(result.events, complete=False))
        self.current_batch.metadata["usage_coverage"] = combine_coverage(coverages)
        self.current_batch.metadata["recording_delivery"] = {
            "status": "incomplete" if self._delivery_errors else "handlers_completed",
            "diagnostic_count": len(self._delivery_errors),
            "diagnostics": copy.deepcopy(self._delivery_errors[:20]),
            "basis": "handler_delivery; caller verifies terminal files after batch write",
        }

        # Include T3 metadata if provided
        if "duration" in kwargs:
            self.current_batch.metadata["duration"] = kwargs["duration"]
        if "seeds_used" in kwargs:
            self.current_batch.metadata["seeds_used"] = kwargs["seeds_used"]

        self._flush_current_batch()
        self.current_batch = None
        self.batch_match_ids = []

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def preflight_match(self, match_id: str) -> None:
        """Check a destination without activating a lifecycle or invoking callbacks."""
        path = self._recording_path(match_id)
        if os.path.lexists(path):
            raise FileExistsError(f"Recording destination already exists: {path}")

    def _recording_path(self, identifier: str, *, prefix: str = "") -> str:
        """Resolve the contract's filename within this Recorder's output directory."""
        if (
            not isinstance(identifier, str)
            or not identifier
            or "/" in identifier
            or "\\" in identifier
            or "\x00" in identifier
            or PureWindowsPath(identifier).drive
        ):
            raise ValueError("Recorder identifier must be a non-empty filename component")
        directory = Path(self.output_dir).resolve()
        path = directory / f"{prefix}{identifier}.json"
        if path.resolve().parent != directory:
            raise ValueError("Recorder identifier resolves outside the output directory")
        return str(path)

    @staticmethod
    def _timestamp_to_iso(timestamp: Optional[Any]) -> Optional[str]:
        if isinstance(timestamp, (int, float)):
            return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).isoformat()
        return None

    def _context_iso_timestamp(self, context: Optional[EventContext]) -> Optional[str]:
        if not context:
            return None
        return self._timestamp_to_iso(context.get("timestamp"))

    def _flush_current_match(self) -> None:
        if not self.current_match or not self.current_match_path:
            return
        self._atomic_write(self.current_match_path, self.current_match.to_dict())

    def _flush_current_batch(self, *, overwrite: bool = True) -> None:
        if self.current_batch is None:
            return
        self.current_batch.metadata["matches_started_observed"] = len(
            self.current_batch.match_attempts
        )
        self.current_batch.metadata["terminal_records_referenced"] = len(
            self.current_batch.match_refs
        )
        path = self._recording_path(self.current_batch.batch_id, prefix="batch_")
        self._atomic_write(path, self.current_batch.to_dict(), overwrite=overwrite)

    @staticmethod
    def inspect_batch(path: Union[str, os.PathLike[str]]) -> Dict[str, Any]:
        """Read/verify evidence only. Never resume, repair or replay an execution."""
        path = Path(path).resolve()
        data = read_json_projection(path)
        if data.get("schema_type") != "batch":
            raise ValueError("Expected a Batch Record")
        lifecycle = data.get("metadata", {}).get("lifecycle")
        status = (
            "legacy_coverage_unknown"
            if not lifecycle or lifecycle.get("schema_version") != 1
            else "closed" if lifecycle.get("status") == "closed" else "inconclusive"
        )
        references = {item["match_id"]: item for item in data.get("match_attempts", [])}
        references.update({item["match_id"]: item for item in data.get("match_refs", [])})
        inspected = []
        for match_id, ref in references.items():
            target = path.parent / ref["filename"]
            expected = ref.get("record_sha256")
            try:
                if not target.resolve().is_relative_to(path.parent):
                    raise ValueError("Reference escapes Batch directory")
                payload = target.read_bytes()
                actual = hashlib.sha256(payload).hexdigest()
                if expected and (actual != expected or len(payload) != ref.get("size_bytes")):
                    state = "integrity_mismatch"
                elif expected:
                    state = "fixed_available"
                else:
                    state = "mutable_path"
            except FileNotFoundError:
                state, actual = "unavailable", None
            except (OSError, ValueError):
                state, actual = "unavailable", None
            inspected.append(
                {"match_id": match_id, **ref, "state": state, "observed_sha256": actual}
            )
        return {
            "batch_id": data["batch_id"],
            "status": status,
            "lifecycle": lifecycle,
            "references": inspected,
            "resume_authorized": False,
            "observation_scope": "persisted_recorder_events_only",
        }

    def _serialize_event(self, event: Event) -> Dict[str, Any]:
        return {
            "type": event.type.value if hasattr(event.type, "value") else event.type,
            "data": copy.deepcopy(event.data),
            "context": copy.deepcopy(event.context),
            "timestamp": event.timestamp,
            "duration": event.duration,
        }

    def _atomic_write(self, path: str, payload: Dict[str, Any], *, overwrite: bool = True) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", delete=False, dir=os.path.dirname(path)
            ) as tmp_file:
                tmp_path = tmp_file.name
                json.dump(payload, tmp_file, indent=2, allow_nan=False)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            if overwrite:
                replace_projection_file(tmp_path, path)
            else:
                # Same-directory hard link: publish complete bytes only if absent.
                # Unsupported filesystems fail clearly, never fall back to clobber.
                os.link(tmp_path, path)
            if hasattr(os, "O_DIRECTORY"):
                directory = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            if tmp_path is not None and os.path.exists(tmp_path):
                os.unlink(tmp_path)

    @staticmethod
    def load_match(path: Union[str, os.PathLike[str]]) -> Dict[str, Any]:
        """Load a match recording from disk.

        Args:
            path: Path to the match JSON file

        Returns:
            Normalized match data dictionary

        Raises:
            ValueError: If schema version is unsupported or missing
        """
        resolved = os.fspath(path)
        with open(resolved, "r", encoding="utf-8") as handle:
            raw: Dict[str, Any] = json.load(handle)
        if not isinstance(raw, dict):
            raise ValueError("Invalid Record: expected a JSON object")

        # Enforce schema version
        schema_version = raw.get("schema_version")
        if not schema_version:
            raise ValueError(
                f"Missing schema_version in {Path(resolved).name}. "
                f"Expected schema version {Recorder.SCHEMA_VERSION}"
            )
        if schema_version != Recorder.SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported schema version: {schema_version}. "
                f"Expected schema version {Recorder.SCHEMA_VERSION}"
            )

        # Extract metadata
        metadata = raw.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("Invalid metadata format: expected dict")
        events = raw.get("events", [])
        if not isinstance(events, list):
            raise ValueError("Invalid events format: expected list")
        for index, event in enumerate(events):
            if (
                not isinstance(event, dict)
                or not isinstance(event.get("type"), str)
                or not event["type"]
            ):
                raise ValueError(f"Invalid events[{index}]: expected event object with type")
            for key in ("data", "context"):
                if not isinstance(event.get(key, {}), dict):
                    raise ValueError(f"Invalid events[{index}].{key}: expected dict")
            for key in ("timestamp", "duration"):
                if key in event:
                    value = event[key]
                    if (
                        isinstance(value, bool)
                        or not isinstance(value, (int, float))
                        or not math.isfinite(value)
                    ):
                        raise ValueError(f"Invalid events[{index}].{key}: expected finite number")
        final_state = raw.get("final_state", {})
        if not isinstance(final_state, dict):
            raise ValueError("Invalid final_state format: expected dict")
        seed = raw.get("seed")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
            raise ValueError("Invalid seed: expected integer or null")

        # Ensure match_id is present
        if not metadata.get("match_id"):
            metadata["match_id"] = raw.get("match_id") or Path(resolved).stem

        return {
            "schema_version": schema_version,
            "events": events,
            "winner": raw.get("winner"),
            "final_state": final_state,
            "seed": seed,
            "metadata": metadata,
            "api_usage_summary": raw.get("api_usage_summary"),
            "collector_data": raw.get("collector_data"),
        }

    def _context_value(self, context: Optional[EventContext], key: str) -> Optional[Any]:
        if context and key in context:
            return dict(context)[key]
        if self.session and key == "session_id":
            return self.session.session_id
        return None

    def _get_agentdeck_version(self) -> str:
        try:
            from .. import __version__

            return __version__
        except ImportError:
            return "unknown"

    def _get_git_info(self) -> Optional[Dict[str, Any]]:
        try:
            repository_root = subprocess.run(
                ["git", "rev-parse", "--show-toplevel"],
                capture_output=True,
                check=True,
                text=True,
            ).stdout.strip()
            commit_hash = subprocess.run(
                ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
            ).stdout.strip()
            branch = subprocess.run(
                ["git", "branch", "--show-current"], capture_output=True, text=True, check=True
            ).stdout.strip()
            status = subprocess.run(
                ["git", "status", "--porcelain", "--untracked-files=normal"],
                capture_output=True,
                text=True,
                check=True,
            )
            dirty = bool(status.stdout.strip())
            return {
                "commit": commit_hash,
                "branch": branch,
                "dirty": dirty,
                "scope": "process_working_directory_repository",
                "repository": Path(repository_root).name,
            }
        except (subprocess.CalledProcessError, FileNotFoundError):
            # Git not available or not a git repository
            return None

    def _get_player_configs(self, players, game=None) -> Dict[str, Dict[str, Any]]:
        configs: Dict[str, Dict[str, Any]] = {}
        for player in players:
            if hasattr(player, "describe"):
                config = copy.deepcopy(player.describe())
            else:
                config = {
                    "name": player.name,
                    "type": player.__class__.__name__,
                    "module": player.__class__.__module__,
                }
            if "templates" in config:
                origins = config.get("template_origins", {})
                config["effective_templates"] = {
                    phase: {"template": template, "origin": origins.get(phase, "unknown")}
                    for phase, template in config["templates"].items()
                }
                override = getattr(game, "default_handshake_template", None)
                if getattr(player, "_uses_default_handshake_template", False) and override:
                    config["effective_templates"]["handshake"] = {
                        "template": override,
                        "origin": "game",
                    }
            configs[player.name] = config
        return configs

    def _get_game_config(self, game) -> Dict[str, Any]:
        if hasattr(game, "describe"):
            return copy.deepcopy(game.describe())
        return {
            "name": game.__class__.__name__,
            "module": game.__class__.__module__,
            "allowed_actions": list(getattr(game, "allowed_actions", [])),
            "config": {},
        }

    def _get_game_version(self, game) -> Dict[str, Any]:
        prepared = getattr(game, "_agentdeck_prepared_game_version", None)
        if prepared is not None:
            return copy.deepcopy(prepared)
        if hasattr(game, "describe_version"):
            return copy.deepcopy(game.describe_version())
        from .game_version import describe_game_version

        return describe_game_version(game)

    def _get_configuration(self, game, players) -> Dict[str, Any]:
        configuration = {
            "agentdeck_version": self._get_agentdeck_version(),
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "game": self._get_game_config(game),
            "game_version": self._get_game_version(game),
            "players": list(self._get_player_configs(players).values()),
        }
        return configuration

    def _calculate_batch_statistics(self, results: List[MatchResult]) -> Dict[str, Any]:
        from .outcomes import statistics

        return statistics(results)


__all__ = ["Recorder", "RecorderCollector"]
