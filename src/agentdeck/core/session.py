"""Session and configuration data structures for AgentDeck."""

from __future__ import annotations

import copy
import os
import json
import hashlib
import time
import uuid
from functools import wraps
from threading import RLock
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from .types import LogLevel
from .configuration import (
    ConfigurationError,
    canonical_bytes,
    session_diagnostics,
    session_snapshot,
)
from ._durable_json import read_json_projection, replace_atomic, write_once
from ._producer import agentdeck_producer

if TYPE_CHECKING:
    from ..monitors import Monitor
    from .assembly import PreparedAssembly


def _serialized(method):
    """One context owns its lifecycle; serialize local preparation/record writes."""

    @wraps(method)
    def call(self, *args, **kwargs):
        with self._record_lock:
            return method(self, *args, **kwargs)

    return call


@dataclass
class ConclusionPolicy:
    """Policy for post-match conclusion phase."""

    enabled: bool = True
    mode: str = "all"  # one of: all, winner, loser, specific
    player: Optional[str] = None  # required when mode == "specific"

    def __post_init__(self) -> None:
        valid_modes = {"all", "winner", "loser", "specific"}
        if self.mode not in valid_modes:
            raise ValueError(
                f"ConclusionPolicy.mode must be one of {sorted(valid_modes)}, got '{self.mode}'"
            )
        if self.mode == "specific" and not self.player:
            raise ValueError("ConclusionPolicy.player is required when mode == 'specific'")


@dataclass
class AgentDeckConfig:
    """User-facing configuration for an AgentDeck session."""

    seed: Optional[int] = None
    run_dir: str = "agentdeck_runs"  # Base directory for all session runs
    provider_call_custody: str = "volatile"
    max_turns: int = 1000
    log_level: Optional[LogLevel] = LogLevel.INFO
    log_file_levels: Optional[List[LogLevel]] = None
    log_format: str = "simple"
    concurrency: int = 1  # Number of parallel workers (1 = sequential)
    unavailable_match_policy: str = field(
        default="continue",
        metadata={"prepared_identity_omit_default": True},
    )  # one of: continue, stop_batch
    monitors: Optional[List["Monitor"]] = None  # Console-level observers (progress, hardware, etc.)
    pairing_policy: str = "none"  # one of: none, paired_side_swap
    first_player_policy: str = "random"  # one of: random, fixed, alternating
    fixed_first_player_index: int = 0
    conclusion: ConclusionPolicy = field(default_factory=ConclusionPolicy)
    interaction_protocol: Optional[str] = field(
        default=None, metadata={"prepared_identity_omit_default": True}
    )

    def __post_init__(self):
        """Use the same diagnostics in direct construction and preparation."""
        diagnostics = session_diagnostics(self)
        if diagnostics:
            raise ConfigurationError(diagnostics)

    def _snapshot(self) -> "AgentDeckConfig":
        """Revalidate mutable declarations and detach policy, retaining live observers."""
        return replace(
            self,
            conclusion=copy.copy(self.conclusion),
            monitors=list(self.monitors) if self.monitors is not None else None,
            log_file_levels=(
                list(self.log_file_levels)
                if isinstance(self.log_file_levels, list)
                else self.log_file_levels
            ),
        )

    def _file_levels(self) -> List[LogLevel]:
        if self.log_file_levels is None:
            return [LogLevel.INFO, LogLevel.DEBUG]
        return list(self.log_file_levels)


@dataclass
class SessionContext:
    """Resolved session metadata derived from :class:`AgentDeckConfig`."""

    config: AgentDeckConfig
    session_id: str
    started_at: float
    log_directory: str
    record_directory: str
    log_file_levels: List[LogLevel] = field(default_factory=list)
    _configuration_bound: bool = field(default=True, repr=False)
    _prepared_activation: Optional[Dict[str, str]] = field(
        default=None, init=False, repr=False, compare=False
    )
    _record: Optional[Dict[str, Any]] = field(default=None, init=False, repr=False, compare=False)
    _record_lock: Any = field(default_factory=RLock, init=False, repr=False, compare=False)
    _record_error: Optional[Exception] = field(default=None, init=False, repr=False, compare=False)
    _producer: Optional[dict] = field(default=None, init=False, repr=False, compare=False)
    _resolved_config: Optional[AgentDeckConfig] = field(
        default=None, init=False, repr=False, compare=False
    )

    @classmethod
    def reserve(cls, run_dir: str | Path = "agentdeck_runs") -> "SessionContext":
        """Begin a durable Session before loading or resolving an Assembly."""
        context = cls.create(AgentDeckConfig(run_dir=str(run_dir)))
        context._configuration_bound = False
        return context

    @classmethod
    def create(cls, config: AgentDeckConfig) -> "SessionContext":
        """
        Create a new session context from configuration.

        Per SPEC-AGENTDECK §4: Creates unified directory structure:
        {run_dir}/{session_id}/logs/
        {run_dir}/{session_id}/records/
        """
        config = config._snapshot()
        timestamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
        random_suffix = str(uuid.uuid4())[:6]
        session_id = f"session_{timestamp}_{random_suffix}"

        # Bind host paths once, even when the caller later changes directory.
        # The authored run_dir and portable receipt paths remain unchanged.
        session_base = Path(config.run_dir).resolve() / session_id
        log_directory = os.path.join(session_base, "logs")
        record_directory = os.path.join(session_base, "records")

        context = cls(
            config=config,
            session_id=session_id,
            started_at=time.time(),
            log_directory=log_directory,
            record_directory=record_directory,
            log_file_levels=config._file_levels(),
        )
        context._producer = agentdeck_producer()
        context.ensure_directories()
        context._initialize_record()
        return context

    @property
    def directory(self) -> Path:
        return Path(self.record_directory).parent

    @property
    def record_path(self) -> Path:
        """Consolidated cycle projection, distinct from immutable prepared plans."""
        return Path(self.record_directory) / f"{self.session_id}.json"

    @_serialized
    def read_record(self) -> Dict[str, Any]:
        """Read the current disk projection with bounded Windows sharing retries.

        Returns a detached snapshot, not a liveness guarantee or an immutable
        citation. Missing files, persistent access failures and malformed JSON
        propagate. Reading never reconstructs or updates a Session.
        """
        record = read_json_projection(self.record_path)
        if (
            not isinstance(record, dict)
            or record.get("schema_type") != "session"
            or record.get("session_id") != self.session_id
        ):
            raise ValueError("Expected the Session Record for this context")
        return record

    def _reference(self, path: Path) -> dict:
        return {
            "path": path.relative_to(self.directory).as_posix(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    def _initialize_record(self) -> None:
        record: dict[str, Any] = {
            "schema_type": "session",
            "schema_version": "1.2",
            "producer": copy.deepcopy(self._producer),
            "session_id": self.session_id,
            "started_at": self.started_at,
            "activated_at": None,
            "ended_at": None,
            "status": "open",
            "failed": None,
            "activation": None,
            "preparations": [],
            "prepared_plans": [],
            "batches": [],
            "sources": {"identity": self._reference(self.directory / "session.json")},
            "revision": 0,
            "updated_at": self.started_at,
        }
        write_once(self.record_path, record, identical_ok=False)
        self._record = record

    def _require_open(self) -> None:
        if (self.directory / "closure.json").exists():
            raise ValueError(f"Session already closed: {self.session_id}")

    def _publish_record(self, **changes) -> None:
        # Manually reconstructed historical contexts are not backfilled/resumed.
        if self._record is None:
            return
        if self._record_error is not None:
            raise RuntimeError(
                f"Session Record needs reconciliation after a failed update: {self.record_path}"
            ) from self._record_error
        record = copy.deepcopy(self._record)
        record.update(changes)
        record["revision"] += 1
        record["updated_at"] = time.time()
        try:
            replace_atomic(self.record_path, record)
        except Exception as exc:
            # A later close must not publish an apparently complete summary that
            # omits an earlier durable fact (or rolls back an uncertain replace).
            self._record_error = exc
            raise
        self._record = record

    def _append_reference(self, collection: str, reference: dict) -> None:
        if self._record is not None and reference not in self._record[collection]:
            self._publish_record(**{collection: [*self._record[collection], reference]})

    @_serialized
    def _record_batch(self, batch_id: str) -> None:
        """Index a begun Batch, without claiming its Record already exists."""
        self._require_open()
        self._append_reference("batches", {"batch_id": batch_id})

    def require_unused(self) -> None:
        """A Session is one power cycle, not a reusable execution identifier."""
        if (self.directory / "activation.json").exists() or (
            self.directory / "closure.json"
        ).exists():
            raise ValueError(f"Session already used: {self.session_id}")

    @property
    def _policy(self) -> AgentDeckConfig:
        return self._resolved_config or self.config

    def _check_policy(self, config: AgentDeckConfig) -> None:
        if self._configuration_bound and session_snapshot(self._policy) != session_snapshot(config):
            raise ValueError(
                f"Session configuration does not match prepared run: {self.session_id}"
            )

    @_serialized
    def bind_configuration(self, config: AgentDeckConfig) -> None:
        """Bind an unstarted reservation to the revalidated run's configuration."""
        self.require_unused()
        config = config._snapshot()
        self._check_policy(config)
        # Paths belong to this Session; portable policy belongs to the AssemblyRun.
        self._resolved_config = config
        self.config = config._snapshot()
        self.log_file_levels = config._file_levels()
        self._configuration_bound = True

    @_serialized
    def _bind_prepared_execution(self, prepared: "PreparedAssembly", run_name: str) -> None:
        """Bind a revalidated executor plan, never select from report history."""
        self.require_unused()
        if run_name not in {run["name"] for run in prepared.assembly["runs"]}:
            raise ValueError("Run absent from prepared Assembly")
        path = self.preserve_plan(prepared)
        self._prepared_activation = {
            "plan_sha256": prepared.plan_sha256,
            "run_name": run_name,
            "path": path.relative_to(self.directory).as_posix(),
        }

    @_serialized
    def activate(self) -> None:
        self.require_unused()
        config = self.config._snapshot()
        # A host may retain the reservation during prepared execution. Do not
        # let a callback change its bound policy after the plan was verified.
        if self._resolved_config is not None:
            self._check_policy(config)
        self._resolved_config = self._resolved_config or config
        self.log_file_levels = self._resolved_config._file_levels()
        self.ensure_directories()
        value = {
            "schema_type": "session_activation",
            "schema_version": 2,
            "session_id": self.session_id,
            "activated_at": time.time(),
            "execution_mode": "prepared" if self._prepared_activation is not None else "direct",
            "configuration": session_snapshot(self._resolved_config),
        }
        if self._prepared_activation is not None:
            value["preparation"] = dict(self._prepared_activation)
        write_once(
            self.directory / "activation.json",
            value,
            identical_ok=False,
        )
        self._publish_record(
            activated_at=value["activated_at"],
            activation={
                key: value[key]
                for key in ("execution_mode", "configuration", "preparation")
                if key in value
            },
            sources={
                **(self._record["sources"] if self._record else {}),
                "activation": self._reference(self.directory / "activation.json"),
            },
        )
        self._configuration_bound = True

    @_serialized
    def close(self, *, failed: bool = False) -> None:
        """Record observed closure; an absent file is deliberately inconclusive."""
        self._require_open()
        ended_at = time.time()
        write_once(
            self.directory / "closure.json",
            {
                "schema_version": 1,
                "session_id": self.session_id,
                "closed_at": ended_at,
                "failed": failed,
            },
            identical_ok=False,
        )
        self._publish_record(
            ended_at=ended_at,
            status="closed",
            failed=failed,
            sources={
                **(self._record["sources"] if self._record else {}),
                "closure": self._reference(self.directory / "closure.json"),
            },
        )

    @_serialized
    def preserve_preparation(
        self, report, *, run_name: str | None = None, supersedes: Path | None = None
    ) -> Path:
        """Copy the complete report locally, preserving every prior revision."""
        self._require_open()
        self.ensure_directories()
        envelope = {
            "schema_version": 2,
            "schema_type": "session_preparation",
            "session_id": self.session_id,
            "run_name": run_name,
            "report": report.as_dict(),
            "observed_at": report.observed_at,
            "timing_basis": "local_wall_clock_observation_unix_seconds",
        }
        if report.prepared is not None:
            envelope["source_package_path"] = self._preserve_plan_sources(report.prepared)
        else:
            bundle = report.source_bundle()
            # Verify the report binding and bytes before publishing any reference.
            # No workspace read here: invalid A may already have been replaced by B.
            sources = report.read_sources(envelope["report"], source_bundle=bundle)
            for source in sources:
                source.source_bytes()
            relative = f"preparation_sources/{bundle['report_sha256']}.json"
            write_once(self.directory / relative, bundle)
            envelope["source_package_path"] = relative
        if supersedes is not None:
            previous = Path(supersedes).resolve()
            if previous.parent != (self.directory / "preparations").resolve():
                raise ValueError("Superseded preparation must belong to this Session")
            value = json.loads(previous.read_bytes())
            if (
                value.get("session_id") != self.session_id
                or value.get("schema_type") != "session_preparation"
                or previous.stem != hashlib.sha256(canonical_bytes(value)).hexdigest()
            ):
                raise ValueError("Superseded preparation identity/integrity mismatch")
            reference = self._reference(previous)
            if self._record is None or reference not in self._record["preparations"]:
                raise ValueError("Superseded preparation bytes are not the registered observation")
            envelope["supersedes"] = reference
        digest = hashlib.sha256(canonical_bytes(envelope)).hexdigest()
        path = self.directory / "preparations" / f"{digest}.json"
        write_once(path, envelope)
        first = self.directory / "preparation.json"
        try:
            write_once(first, envelope)
        except ValueError:
            # The first report is historical, never an alias for the newest report.
            if not first.is_file() or first.is_symlink():
                raise
        self._append_reference("preparations", self._reference(path))
        return path

    @_serialized
    def preserve_plan(self, prepared) -> Path:
        """Keep the requested plan even if revalidation observes different source."""
        self._require_open()
        source_package_path = self._preserve_plan_sources(prepared)
        path = self.directory / "prepared" / f"{prepared.plan_sha256}.json"
        write_once(
            path,
            {
                "schema_version": 2,
                "session_id": self.session_id,
                "prepared": prepared.as_dict(),
                "source_package_path": source_package_path,
            },
        )
        self._append_reference(
            "prepared_plans", {**self._reference(path), "plan_sha256": prepared.plan_sha256}
        )
        return path

    def _preserve_plan_sources(self, prepared) -> str:
        relative = f"prepared_sources/{prepared.plan_sha256}.json"
        # A plan reconstructed from legacy identity alone cannot supply original
        # bytes. Keep the expected location explicit; absence remains unavailable.
        # Revalidation can populate this location only from exactly matching bytes.
        if all(artifact.content_base64 is not None for artifact in prepared.artifacts):
            for artifact in prepared.artifacts:
                artifact.source_bytes()
            write_once(self.directory / relative, prepared.source_bundle())
        return relative

    @property
    def seed(self) -> Optional[int]:
        """Use the Console seed for Recorder metadata, including a Console override."""
        return self._policy.seed

    @property
    def max_turns(self) -> int:
        """Expose the configured max turns."""
        return self._policy.max_turns

    @property
    def log_level(self) -> Optional[LogLevel]:
        """Expose the configured console log level."""
        return self._policy.log_level

    @property
    def log_format(self) -> str:
        """Expose the configured log format."""
        return self._policy.log_format

    def ensure_directories(self) -> None:
        """Create log and recording directories if they do not exist."""
        Path(self.log_directory).mkdir(parents=True, exist_ok=True)
        Path(self.record_directory).mkdir(parents=True, exist_ok=True)
        identity = {
            "schema_version": 1,
            "session_id": self.session_id,
            "started_at": self.started_at,
        }
        if self._producer is not None:
            identity.update(
                schema_type="session_identity", schema_version=3, producer=self._producer
            )
        write_once(self.directory / "session.json", identity)

    @property
    def producer(self) -> dict[str, Any] | None:
        """Return an inspection copy of the producer captured at Session creation."""
        return copy.deepcopy(self._producer)

    @property
    def provider_call_directory(self) -> str:
        """Return the execution-host path for durable provider-call custody."""

        return str(Path(self.record_directory).parent / "provider_calls")

    def metadata(self) -> Dict[str, Any]:
        """Provide a lightweight metadata snapshot for recordings/logs."""
        return {
            "session_id": self.session_id,
            "seed": self.seed,
            "started_at": self.started_at,
        }


@dataclass(frozen=True)
class _SessionView:
    """Read-only facade access to Console's one authoritative session state."""

    _state: object
    _context: SessionContext

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name == "config":
            return self._context._policy._snapshot()
        if hasattr(self._state, name):
            value = getattr(self._state, name)
        else:
            value = getattr(self._context, name)
        return tuple(value) if isinstance(value, list) else value


__all__ = ["AgentDeckConfig", "ConclusionPolicy", "SessionContext"]

# Backwards compatibility for older spec references
SessionConfig = AgentDeckConfig
__all__.append("SessionConfig")
