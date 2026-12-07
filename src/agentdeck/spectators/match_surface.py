"""Match Surface projection spectator and sinks."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol

from ..core.base.spectator import Spectator
from ..core.types import Event, EventContext, MatchResult


class MarkerProvider(Protocol):
    """Provider for mechanical presentation markers."""

    def markers_for_frame(self, frame: Dict[str, Any]) -> List[Dict[str, Any]]: ...


class MatchSurfaceSink(Protocol):
    """Sink for projected Match Surface documents."""

    def start(self, document: Dict[str, Any]) -> None: ...

    def frame(self, frame: Dict[str, Any]) -> None: ...

    def finish(self, document: Dict[str, Any]) -> None: ...


class InMemorySink:
    """Store the latest completed Match Surface document in memory."""

    def __init__(self) -> None:
        self.document: Optional[Dict[str, Any]] = None
        self.frames: List[Dict[str, Any]] = []
        self.started: Optional[Dict[str, Any]] = None

    def start(self, document: Dict[str, Any]) -> None:
        self.started = copy.deepcopy(document)
        self.frames = []
        self.document = None

    def frame(self, frame: Dict[str, Any]) -> None:
        self.frames.append(copy.deepcopy(frame))

    def finish(self, document: Dict[str, Any]) -> None:
        self.document = copy.deepcopy(document)


class JsonArtifactSink:
    """Write one deterministic JSON Match Surface artifact per match."""

    def __init__(self, output_dir: str | Path) -> None:
        self.output_dir = Path(output_dir)
        self.last_path: Optional[Path] = None

    def start(self, document: Dict[str, Any]) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.last_path = None

    def frame(self, frame: Dict[str, Any]) -> None:
        return None

    def finish(self, document: Dict[str, Any]) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        match_id = str((document.get("match") or {}).get("match_id") or "match")
        if match_id in {".", ".."} or any(
            char in '/\\<>:"|?*' or ord(char) < 32 for char in match_id
        ):
            raise ValueError("match_id must be a filename, not a path")
        target = self.output_dir / f"{match_id}.json"
        payload = (
            json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
            + "\n"
        )

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(self.output_dir)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        self.last_path = target


class MatchSurfaceProjector(Spectator):
    """Project canonical Core events into the viewer-facing Match Surface protocol."""

    def __init__(
        self,
        *,
        sink: MatchSurfaceSink,
        redactor: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        marker_providers: Optional[List[MarkerProvider]] = None,
        logger: Any = None,
    ) -> None:
        super().__init__(logger=logger)
        self.sink = sink
        self.redactor = redactor
        self.marker_providers = list(marker_providers or [])
        self.diagnostics: List[Dict[str, Any]] = []
        self.document: Optional[Dict[str, Any]] = None
        self.frames: List[Dict[str, Any]] = []
        self.resolutions: List[Dict[str, Any]] = []
        self.markers: List[Dict[str, Any]] = []
        self.handshakes: List[Dict[str, Any]] = []
        self.conclusions: List[Dict[str, Any]] = []
        self._provisional = False
        self._redaction_failed = False
        from ..core.usage import UsageAccumulator

        self.accounting = UsageAccumulator()

    def on_match_start(
        self,
        game: Any,
        players: List[Any],
        match_id: Optional[str] = None,
        context: Optional[EventContext] = None,
        **kwargs: Any,
    ) -> None:
        """Initialize a Match Surface document at match start."""
        match_id = match_id or (context or {}).get("match_id") or "unknown_match"
        if (
            self.document is not None
            and self._provisional
            and (self.document.get("source") or {}).get("match_id") == match_id
        ):
            # A caller may supply lifecycle events before the match envelope.
            # Enrich that provisional document, but never reuse a completed one.
            match = self.document["match"]
            match["game"] = (
                game
                if isinstance(game, str)
                else (game.__class__.__name__ if game is not None else kwargs.get("game"))
            )
            if "player_summaries" in kwargs:
                self.document["players"] = copy.deepcopy(kwargs["player_summaries"])
            elif players:
                self.document["players"] = [self._player_summary(player) for player in players]
            provenance = kwargs.get("provenance")
            if provenance is not None:
                self.document["source"]["provenance"] = copy.deepcopy(provenance)
            if "seed" in kwargs:
                match["seed"] = kwargs["seed"]
            self._provisional = False
            self._emit_sink("start", self.document)
            return
        self.frames = []
        self.resolutions = []
        self.markers = []
        self.handshakes = []
        self.conclusions = []
        self.diagnostics = []
        self._provisional = False
        self._redaction_failed = False
        from ..core.usage import UsageAccumulator

        self.accounting = UsageAccumulator()
        self.document = {
            "schema_type": "match_surface",
            "schema_version": "0.2",
            "source": {
                "record_schema_version": "2.0",
                "match_id": match_id,
                "provenance": copy.deepcopy(kwargs.get("provenance") or {}),
            },
            "match": {
                "match_id": match_id,
                "game": (
                    game
                    if isinstance(game, str)
                    else (game.__class__.__name__ if game is not None else kwargs.get("game"))
                ),
                "seed": kwargs.get("seed"),
                "winner": None,
                "turns": None,
                "metadata": {
                    key: copy.deepcopy(value)
                    for key, value in kwargs.items()
                    if key not in {"provenance", "seed"}
                },
            },
            "players": (
                copy.deepcopy(kwargs["player_summaries"])
                if "player_summaries" in kwargs
                else [self._player_summary(player) for player in players]
            ),
            "handshakes": self.handshakes,
            "frames": self.frames,
            "resolutions": self.resolutions,
            "conclusions": self.conclusions,
            "markers": self.markers,
            "economics": self._empty_economics(),
            "diagnostics": self.diagnostics,
        }
        self._emit_sink("start", self.document)

    def on_player_handshake_start(self, event: Event) -> None:
        self._append_lifecycle_event("started", event, self.handshakes)

    def on_player_handshake_complete(self, event: Event) -> None:
        self._append_lifecycle_event("accepted", event, self.handshakes)

    def on_player_handshake_abort(self, event: Event) -> None:
        self._append_lifecycle_event("rejected", event, self.handshakes)

    def on_player_conclusion(self, event: Event) -> None:
        self._append_lifecycle_event("agent_self_report", event, self.conclusions)

    def on_player_action_parse_failed(self, event: Event) -> None:
        # A failed parse consumed a call even though it produced no gameplay frame.
        if self.document is None:
            self.on_match_start(None, [], match_id=(event.context or {}).get("match_id"))
            self._provisional = True
        self._observe_economics(event.data)

    def on_gameplay(self, event: Event) -> None:
        """Project one canonical gameplay event into one frame."""
        if self.document is None:
            match_id = (event.context or {}).get("match_id") or (event.data or {}).get("match_id")
            self.on_match_start(None, [], match_id=match_id)
            self._provisional = True

        data = event.data or {}
        assert self.document is not None
        self._observe_economics(data)
        frame = self._project_frame(event, data)
        frame_markers = self._markers_for_frame(frame)
        frame["markers"] = frame_markers
        self.frames.append(frame)
        self.markers.extend(frame_markers)
        self._emit_sink("frame", frame)

    def on_phase_resolved(self, event: Event) -> None:
        """Preserve one joint transition separately from its decision frames."""
        if self.document is None:
            match_id = (event.context or {}).get("match_id")
            self.on_match_start(None, [], match_id=match_id)
            self._provisional = True

        data = event.data or {}
        required = {
            "mechanic",
            "phase_index",
            "participants",
            "decision_ids",
            "skipped_players",
            "state_before",
            "state_after",
            "rng_label",
        }
        missing = sorted(required - set(data))
        if missing:
            raise ValueError(f"Phase resolution missing canonical fields: {', '.join(missing)}")
        resolution = copy.deepcopy(data)
        resolution["state_delta"] = self._state_delta(data["state_before"], data["state_after"])
        resolution["source_event"] = {
            "type": getattr(event.type, "value", event.type),
            "timestamp": event.timestamp,
            "context": copy.deepcopy(event.context),
        }
        self.resolutions.append(resolution)

    def on_match_end(
        self, result: MatchResult, context: Optional[EventContext] = None, **kwargs: Any
    ) -> None:
        """Finalize and publish the Match Surface document."""
        if self.document is None:
            self.on_match_start(None, [], match_id=(context or {}).get("match_id"))

        assert self.document is not None
        match = self.document["match"]
        match["winner"] = result.winner
        match["turns"] = result.metadata.get("turns", len(self.frames))
        match["final_state"] = copy.deepcopy(result.final_state)
        if result.seed is not None:
            match["seed"] = result.seed
        if result.metadata:
            match["metadata"].update(copy.deepcopy(result.metadata))
        failed_response = result.metadata.get("failed_provider_response")
        if isinstance(failed_response, dict):
            self._observe_economics(failed_response)

        # Record delivery can explicitly mark otherwise terminal evidence as
        # incomplete. Preserve that fact; live/in-memory results use the same
        # mechanical derivation when the Recorder has not enriched metadata.
        coverage = copy.deepcopy(result.metadata.get("usage_coverage") or self.accounting.summary())
        match["metadata"].setdefault("usage_coverage", copy.deepcopy(coverage))
        match["metadata"].setdefault("cost_status", coverage["cost"]["status"])
        self.document["economics"]["coverage"] = coverage
        if not coverage["calls"]["stream_complete"]:
            for key in ("total_cost", "total_tokens", "total_latency_ms"):
                self.document["economics"][key] = None
        if "cost" in result.metadata and result.metadata["cost"] is None:
            self.document["economics"]["total_cost"] = None
        self._emit_sink("finish", self.document)
        self._provisional = False

    def _append_lifecycle_event(
        self, state: str, event: Event, target: List[Dict[str, Any]]
    ) -> None:
        is_handshake = target is self.handshakes
        if self.document is None:
            match_id = (event.context or {}).get("match_id") or (event.data or {}).get("match_id")
            self.on_match_start(None, [], match_id=match_id)
            self._provisional = True
        # The caller passes the current list before a provisional document is
        # created. Resolve it again after MATCH_START because initialization
        # intentionally resets per-match collections.
        target = self.handshakes if is_handshake else self.conclusions
        data = copy.deepcopy(event.data or {})
        assert self.document is not None
        self._observe_economics(data)
        interaction = copy.deepcopy(data.get("interaction") or {})
        entry = {
            "player": data.get("player"),
            "state": state,
            "phase": "handshake" if is_handshake else "conclusion",
            "prompt_text": data.get("prompt_text", interaction.get("prompt_text")),
            "prompt_blocks": data.get("prompt_blocks", interaction.get("prompt_blocks")),
            "response_text": data.get(
                "response_text", data.get("normalized_response", interaction.get("response_text"))
            ),
            "controller_metadata": data.get(
                "controller_metadata", interaction.get("controller_metadata")
            ),
            "usage_info": data.get("usage_info", interaction.get("usage_info")),
            "timestamp": event.timestamp,
        }
        provider_call = data.get("provider_call", interaction.get("provider_call"))
        if provider_call is not None:
            entry["provider_call"] = provider_call
            for key in ("retries", "retry_durations", "attempt_durations"):
                if key in data or key in interaction:
                    entry[key] = copy.deepcopy(data.get(key, interaction.get(key)))
        target.append(entry)

    def _emit_sink(self, method: str, payload: Dict[str, Any]) -> None:
        if self._redaction_failed:
            return
        emitted = copy.deepcopy(payload)
        if self.redactor is not None:
            try:
                emitted = self.redactor(emitted)
                if not isinstance(emitted, dict):
                    raise TypeError("Match Surface redactor must return a dict")
            except Exception as exc:
                self._redaction_failed = True
                self._record_diagnostic(
                    "redaction_error", {"method": method, "error_type": type(exc).__name__}
                )
                raise
        self._call_sink(method, emitted)

    def _project_frame(self, event: Event, data: Dict[str, Any]) -> Dict[str, Any]:
        self._assert_canonical(data)
        interaction = copy.deepcopy(data.get("interaction") or {})
        usage_info = copy.deepcopy(interaction.get("usage_info"))
        frame = {
            "phase_index": data["phase_index"],
            "mechanic": data["mechanic"],
            "player": data.get("player"),
            "state_before": copy.deepcopy(data["state_before"]),
            "state_after": copy.deepcopy(data["state_after"]),
            "state_delta": self._state_delta(data["state_before"], data["state_after"]),
            "turn_context": copy.deepcopy(data["turn_context"]),
            "action": copy.deepcopy(data["action"]),
            "interaction": interaction,
            "economics": {
                "usage_info": usage_info,
                "cost": self._usage_number(usage_info, "cost"),
                "latency_ms": self._usage_number(usage_info, "latency_ms", "latency"),
            },
            "markers": [],
            "source_event": {
                "type": getattr(event.type, "value", event.type),
                "timestamp": event.timestamp,
                "context": copy.deepcopy(event.context),
            },
        }
        if data.get("step_kind") == "decision":
            for key in ("step_kind", "decision_id", "decision_status"):
                frame[key] = copy.deepcopy(data[key])
        return frame

    def _assert_canonical(self, data: Dict[str, Any]) -> None:
        required = {
            "phase_index",
            "mechanic",
            "action",
            "interaction",
            "state_before",
            "state_after",
            "turn_context",
        }
        missing = sorted(required - set(data))
        if data.get("mechanic") == "turn_based" and "player" not in data:
            missing.append("player")
        if missing:
            raise ValueError(f"Gameplay event missing canonical fields: {', '.join(missing)}")
        action = data.get("action")
        if not isinstance(action, dict) or "value" not in action:
            raise ValueError("Gameplay event action must be canonical action.value mapping")
        if "turn_index" in data or "prompt" in data:
            raise ValueError("Gameplay event contains retired v1.3 fields")
        if data.get("step_kind") == "decision":
            if not data.get("player") or not data.get("decision_id"):
                raise ValueError("Decision event must identify its Player and decision slot")
            if data.get("decision_status") not in {"accepted", "skipped"}:
                raise ValueError("Decision event must declare accepted or skipped status")
            if data["state_before"] != data["state_after"]:
                raise ValueError("Decision event must retain an unchanged committed snapshot")

    def _markers_for_frame(self, frame: Dict[str, Any]) -> List[Dict[str, Any]]:
        markers: List[Dict[str, Any]] = []
        for provider in self.marker_providers:
            try:
                for marker in provider.markers_for_frame(copy.deepcopy(frame)):
                    markers.append(self._normalize_marker(marker, frame["phase_index"]))
            except Exception as exc:
                self._record_diagnostic(
                    "marker_provider_error",
                    {"provider": provider.__class__.__name__, "error": str(exc)},
                )
        return markers

    def _normalize_marker(self, marker: Dict[str, Any], phase_index: int) -> Dict[str, Any]:
        normalized = copy.deepcopy(marker)
        normalized.setdefault("phase_index", phase_index)
        normalized.setdefault("source", "projector")
        if normalized["source"] not in {"projector", "upstream"}:
            raise ValueError("Marker source must be projector or upstream")
        normalized.setdefault("severity", "info")
        return normalized

    def _observe_economics(self, data: Dict[str, Any]) -> None:
        """Project all phases from the same deduplicated observed-call ledger."""
        from ..core.recorder import APIUsageTracker

        assert self.document is not None
        self.accounting.observe(data, match_id=self.document["source"]["match_id"])
        coverage = self.accounting.summary(complete=False)
        usage = APIUsageTracker()
        for entry in self.accounting.calls.values():
            # The ledger already scopes identity by Match and Player. Removing
            # the scalar call ID avoids deduplicating two different Players a
            # second time, and recomputation accepts a richer later projection.
            observed = {**entry["usage"], "call_id": None}
            observed.setdefault("model", "unknown")
            try:
                usage.record(observed)
            except (TypeError, ValueError, OverflowError):
                # The call itself was observed, but invalid usage cannot supply
                # a numeric total. Preserve uncertainty without dropping it.
                usage.record({"model": "unknown"})
        economics = self.document["economics"]
        economics.update(
            total_calls=len(self.accounting.calls),
            total_tokens=usage.total_tokens,
            total_cost=usage.total_cost,
            known_total_cost=usage.known_total_cost,
            total_latency_ms=usage.total_latency_ms,
            coverage=coverage,
        )
        if coverage["attempts"]["outcome_unknown"]:
            # Returned usage only covers the surviving response, not additional
            # dispatches whose consumption and latency remain unrepresented.
            for key in ("total_cost", "total_tokens", "total_latency_ms"):
                economics[key] = None

    def _call_sink(self, method: str, payload: Dict[str, Any]) -> None:
        try:
            getattr(self.sink, method)(copy.deepcopy(payload))
        except Exception as exc:
            self._record_diagnostic(
                "sink_error",
                {"sink": self.sink.__class__.__name__, "method": method, "error": str(exc)},
            )

    def _record_diagnostic(self, kind: str, data: Dict[str, Any]) -> None:
        self.diagnostics.append({"kind": kind, "data": data})
        if self.logger:
            self.logger.error(f"MatchSurfaceProjector {kind}: {data}")

    @staticmethod
    def _player_summary(player: Any) -> Dict[str, Any]:
        if hasattr(player, "get_summary"):
            return copy.deepcopy(player.get_summary())
        return {
            "name": getattr(player, "name", str(player)),
            "type": player.__class__.__name__ if player is not None else "UnknownPlayer",
        }

    @staticmethod
    def _empty_economics() -> Dict[str, Any]:
        return {
            "scope": "match_all_phases",
            "scalar_basis": "recorded_usage_scalars; not_repriced",
            "total_calls": 0,
            "total_tokens": 0,
            "total_cost": 0.0,
            "known_total_cost": 0.0,
            "total_latency_ms": 0.0,
        }

    @staticmethod
    def _usage_number(usage_info: Any, *keys: str) -> Optional[float]:
        if not isinstance(usage_info, dict):
            return None
        for key in keys:
            value = usage_info.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
        return None

    @classmethod
    def _state_delta(cls, before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
        delta: Dict[str, Any] = {}
        cls._collect_delta("", before, after, delta)
        return delta

    @classmethod
    def _collect_delta(cls, prefix: str, before: Any, after: Any, delta: Dict[str, Any]) -> None:
        if isinstance(before, dict) and isinstance(after, dict):
            keys = sorted(set(before) | set(after), key=str)
            for key in keys:
                # Escape separators so an authored key "a.b" cannot collide
                # with nested state {"a": {"b": ...}}.
                part = str(key).replace("\\", "\\\\").replace(".", "\\.")
                path = f"{prefix}.{part}" if prefix else part
                if key not in before or key not in after:
                    delta[path] = {
                        "before": copy.deepcopy(before.get(key)),
                        "after": copy.deepcopy(after.get(key)),
                        "before_present": key in before,
                        "after_present": key in after,
                    }
                    continue
                cls._collect_delta(path, before.get(key), after.get(key), delta)
            return
        if before != after:
            delta[prefix] = {
                "before": copy.deepcopy(before),
                "after": copy.deepcopy(after),
            }
