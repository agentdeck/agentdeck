"""Content-addressed preparation and execution of complete AgentDeck assemblies."""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import importlib.util
import inspect
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, Sequence

from .agentdeck import AgentDeck
from ._execution_files import execution_digest, execution_lock, write_execution_artifact
from ._source_loading import authored_source
from .base import Game, Player, Spectator
from .composition import template_file
from .configuration import (
    ConfigurationDiagnostic,
    ConfigurationError,
    canonical_bytes,
    roster_diagnostics,
    session_snapshot,
)
from .provider_call_journal import (
    FilesystemProviderCallJournal,
    ProviderCallJournal,
)
from .recorder import APIUsageTracker, known_usage_cost, known_usage_tokens
from .session import AgentDeckConfig, SessionContext
from ._durable_json import write_once
from ..monitors.base import Monitor

_CREDENTIAL_KEYS = {
    "api_key",
    "access_token",
    "authorization",
    "proxy-authorization",
    "credential",
    "credentials",
    "password",
    "secret",
    "token",
}
_SAFE_RUN_NAME = re.compile(r"[^a-zA-Z0-9_.-]+")
_EXECUTION_RECEIPT_NAME = "assembly-execution.json"
_TEMPLATE_ARGUMENTS = ("handshake_template", "turn_template", "conclusion_template")


@dataclass(frozen=True)
class PlayerFactory:
    """Credential-free declaration of one Player constructor."""

    player_type: type[Player]
    kwargs: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not inspect.isclass(self.player_type) or not issubclass(self.player_type, Player):
            raise ValueError("PlayerFactory.player_type must be an AgentDeck Player class")
        if not isinstance(self.kwargs, Mapping):
            raise ValueError("PlayerFactory.kwargs must be a mapping")
        self._validate_config()

    def _validate_config(self) -> None:
        name = self.kwargs.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("PlayerFactory.kwargs must contain a non-empty Player name")
        forbidden = sorted(_credential_locations(self.kwargs, "player.kwargs"))
        if forbidden:
            raise ValueError(
                "PlayerFactory credentials are execution-host capabilities, not assembly "
                f"configuration: {', '.join(forbidden)}"
            )

        validate = getattr(self.player_type, "validate_factory_config", None)
        if validate is not None:
            validate(self.kwargs)

    @property
    def name(self) -> str:
        return str(self.kwargs["name"])

    def create(self) -> Player:
        """Instantiate the declared Player when execution has authority."""

        self._validate_config()
        return self.player_type(**copy.deepcopy(dict(self.kwargs)))

    def _create_prepared(self, declaration: Mapping[str, Any], source_root: Path) -> Player:
        """Verify declared file inputs and native loaded bytes before inference."""
        kwargs = copy.deepcopy(dict(self.kwargs))
        sources = declaration.get("template_sources", {})
        for name, expected in sources.items():
            path = _resolve_source_artifact(source_root, Path(expected["path"]))
            observed = template_file(path, source_root=source_root)
            if observed != dict(expected):
                raise ValueError(f"Prepared template changed before Player construction: {name}")
            kwargs[name] = path
        player = replace(self, kwargs=kwargs).create() if sources else self.create()
        for name, expected in sources.items():
            phase = name.removesuffix("_template")
            builder = player.prompt_builder
            loaded = getattr(builder, "_template_sources", {}).get(phase)
            if (
                not loaded
                or loaded.get("sha256") != expected["sha256"]
                or getattr(builder, f"_{name}", None) != expected["loaded_text"]
            ):
                raise ValueError(f"Prepared template differs from loaded Player template: {name}")
            # Retain the portable source identity instead of the execution-host path.
            builder._template_sources[phase] = _thaw_json(expected)
        return player

    def describe(self, *, source_root: Path | None = None) -> dict[str, Any]:
        self._validate_config()
        provider = getattr(self.player_type, "PROVIDER", None)
        kwargs = dict(self.kwargs)
        sources = {}
        for name in _TEMPLATE_ARGUMENTS:
            if isinstance(kwargs.get(name), Path):
                path = kwargs[name]
                if source_root is not None:
                    path = _resolve_source_artifact(source_root, path)
                sources[name] = template_file(path, source_root=source_root)
                kwargs[name] = sources[name]
        descriptor: dict[str, Any] = {
            "player_type": _class_identity(self.player_type),
            "kwargs": _describe_value(kwargs, "player.kwargs"),
        }
        if sources:
            descriptor["template_sources"] = sources
        if provider:
            descriptor["provider"] = str(provider)
        model = self.kwargs.get("model")
        if model is not None:
            descriptor["model"] = str(model)
        return descriptor


@dataclass(frozen=True)
class AssemblyRun:
    """One exact AgentDeck.play call inside an Assembly."""

    name: str
    game: Game
    players: Sequence[PlayerFactory]
    matches: int = 1
    seed: int | None = None
    session: AgentDeckConfig = field(default_factory=AgentDeckConfig)
    spectators: Sequence[Spectator] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("AssemblyRun.name must be non-empty")
        _safe_run_name(self.name)
        if not isinstance(self.game, Game):
            raise ValueError("AssemblyRun.game must be an AgentDeck Game")
        if not isinstance(self.matches, int) or isinstance(self.matches, bool) or self.matches < 1:
            raise ValueError("AssemblyRun.matches must be an integer >= 1")
        if self.seed is not None and (
            not isinstance(self.seed, int) or isinstance(self.seed, bool)
        ):
            raise ValueError("AssemblyRun.seed must be an integer or None")
        if not isinstance(self.session, AgentDeckConfig):
            raise ValueError("AssemblyRun.session must be AgentDeckConfig")
        players = tuple(self.players)
        if not players:
            raise ValueError("AssemblyRun.players cannot be empty")
        if any(not isinstance(player, PlayerFactory) for player in players):
            raise ValueError("AssemblyRun.players must contain only PlayerFactory values")
        object.__setattr__(self, "players", players)
        object.__setattr__(self, "spectators", tuple(self.spectators))
        names = [player.name for player in players]
        if len(names) != len(set(names)):
            raise ValueError("AssemblyRun Player names must be unique")
        if any(not isinstance(spectator, Spectator) for spectator in self.spectators):
            raise ValueError("AssemblyRun.spectators must contain only AgentDeck Spectators")

    def describe(self, *, source_root: Path | None = None) -> dict[str, Any]:
        session = {
            item.name: _describe_value(getattr(self.session, item.name), f"session.{item.name}")
            for item in fields(self.session)
            if item.name != "run_dir"
            and not (
                item.metadata.get("prepared_identity_omit_default")
                and getattr(self.session, item.name) == item.default
            )
        }
        return {
            "name": self.name,
            "game": {
                "configuration": _describe_value(self.game.describe(), "game.describe"),
                "version": _describe_value(self.game.describe_version(), "game.version"),
            },
            "players": [player.describe(source_root=source_root) for player in self.players],
            "matches": self.matches,
            "seed": self.seed,
            "session": session,
            "output_root": "execution_host",
            "spectators": [
                _describe_value(spectator, f"spectators[{index}]")
                for index, spectator in enumerate(self.spectators)
            ],
        }


@dataclass(frozen=True)
class Assembly:
    """Complete AgentDeck execution composition."""

    runs: Sequence[AssemblyRun]

    def __post_init__(self) -> None:
        runs = tuple(self.runs)
        if not runs:
            raise ValueError("Assembly.runs cannot be empty")
        if any(not isinstance(run, AssemblyRun) for run in runs):
            raise ValueError("Assembly.runs must contain only AssemblyRun values")
        object.__setattr__(self, "runs", runs)
        names = [run.name for run in runs]
        if len(names) != len(set(names)):
            raise ValueError("Assembly run names must be unique")

    def describe(self, *, source_root: Path | None = None) -> dict[str, Any]:
        return {"runs": [run.describe(source_root=source_root) for run in self.runs]}


@dataclass(frozen=True)
class AssemblyArtifact:
    path: str
    sha256: str
    size: int
    content_base64: str | None = field(default=None, compare=False, repr=False)

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result.pop("content_base64")
        return result

    def as_source(self) -> dict[str, Any]:
        result = self.as_dict()
        if self.content_base64 is not None:
            result["content_base64"] = self.content_base64
        return result

    def source_bytes(self) -> bytes:
        """Verify preserved disk bytes; never read a mutable source path."""
        if self.content_base64 is None:
            raise FileNotFoundError(f"Source bytes were not preserved: {self.path}")
        try:
            payload = base64.b64decode(self.content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"Invalid source encoding: {self.path}") from exc
        if len(payload) != self.size or hashlib.sha256(payload).hexdigest() != self.sha256:
            raise ValueError(f"Source integrity mismatch: {self.path}")
        return payload

    def inspect_source(self) -> dict[str, Any]:
        try:
            self.source_bytes()
            state = "fixed_available"
        except FileNotFoundError:
            state = "unavailable"
        except ValueError:
            state = "integrity_mismatch"
        return {"path": self.path, "sha256": self.sha256, "size": self.size, "state": state}


@dataclass(frozen=True)
class PreparedAssembly:
    schema_version: int
    engine: str
    engine_version: str
    entrypoint: str
    artifacts: tuple[AssemblyArtifact, ...]
    assembly: Mapping[str, Any]
    plan_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "artifacts", tuple(self.artifacts))
        object.__setattr__(self, "assembly", _freeze_json(self.assembly))

    @property
    def total_matches(self) -> int:
        return sum(int(run["matches"]) for run in self.assembly["runs"])

    @property
    def provider_requirements(self) -> tuple[Mapping[str, str], ...]:
        requirements: list[Mapping[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for run in self.assembly["runs"]:
            for player in run["players"]:
                provider = player.get("provider")
                model = player.get("model")
                if not provider or not model:
                    continue
                key = (str(provider), str(model))
                if key in seen:
                    continue
                seen.add(key)
                requirements.append(MappingProxyType({"provider": key[0], "model": key[1]}))
        return tuple(requirements)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "engine": self.engine,
            "engine_version": self.engine_version,
            "entrypoint": self.entrypoint,
            "artifacts": [artifact.as_dict() for artifact in self.artifacts],
            "assembly": _thaw_json(self.assembly),
            "total_matches": self.total_matches,
            "provider_requirements": [dict(item) for item in self.provider_requirements],
            "plan_sha256": self.plan_sha256,
        }

    @classmethod
    def from_dict(
        cls, value: Mapping[str, Any], *, source_bundle: Mapping[str, Any] | None = None
    ) -> "PreparedAssembly":
        sources = {}
        if source_bundle is not None:
            identity = {
                key: value[key]
                for key in (
                    "schema_version",
                    "engine",
                    "engine_version",
                    "entrypoint",
                    "artifacts",
                    "assembly",
                )
            }
            if hashlib.sha256(canonical_bytes(identity)).hexdigest() != value["plan_sha256"]:
                raise ValueError("Prepared plan integrity mismatch")
            if (
                source_bundle.get("schema_version") != 1
                or source_bundle.get("plan_sha256") != value["plan_sha256"]
            ):
                raise ValueError("Source bundle plan/schema mismatch")
            entries = source_bundle["artifacts"]
            sources = {entry["path"]: entry for entry in entries}
            if len(sources) != len(entries) or set(sources) != {
                entry["path"] for entry in value["artifacts"]
            }:
                raise ValueError("Source bundle manifest mismatch")
            for artifact in value["artifacts"]:
                if any(
                    sources[artifact["path"]].get(key) != artifact[key]
                    for key in ("path", "sha256", "size")
                ):
                    raise ValueError("Source bundle identity mismatch")
        prepared = cls(
            schema_version=int(value["schema_version"]),
            engine=str(value["engine"]),
            engine_version=str(value["engine_version"]),
            entrypoint=str(value["entrypoint"]),
            artifacts=tuple(
                AssemblyArtifact(
                    path=str(artifact["path"]),
                    sha256=str(artifact["sha256"]),
                    size=int(artifact["size"]),
                    content_base64=sources.get(artifact["path"], {}).get("content_base64"),
                )
                for artifact in value["artifacts"]
            ),
            assembly=dict(value["assembly"]),
            plan_sha256=str(value["plan_sha256"]),
        )
        _validate_prepared_assembly(prepared)
        for name in ("total_matches", "provider_requirements"):
            if name in value and value[name] != prepared.as_dict()[name]:
                raise ValueError(f"PreparedAssembly {name} does not match its composition")
        return prepared

    def source_bundle(self) -> dict[str, Any]:
        """Export declared material separately from the stable portable plan identity."""
        return {
            "schema_version": 1,
            "plan_sha256": self.plan_sha256,
            "artifacts": [artifact.as_source() for artifact in self.artifacts],
        }


def _validate_prepared_assembly(prepared: PreparedAssembly) -> None:
    payload = prepared.as_dict()
    for key in ("plan_sha256", "total_matches", "provider_requirements"):
        payload.pop(key)
    digest = hashlib.sha256(
        json.dumps(
            payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    if digest != prepared.plan_sha256:
        raise ValueError("PreparedAssembly identity does not match its payload")


@dataclass(frozen=True)
class AssemblyRecordReceipt:
    """Exact binding from one canonical Record to its Assembly match slot."""

    run_name: str
    match_index: int
    effective_seed: int
    match_id: str
    record_sha256: str
    path: Path
    relative_path: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_name": self.run_name,
            "match_index": self.match_index,
            "effective_seed": self.effective_seed,
            "match_id": self.match_id,
            "record_sha256": self.record_sha256,
            "path": self.relative_path,
        }


@dataclass(frozen=True)
class AssemblyRunExecution:
    """Execution receipt for one exact AssemblyRun."""

    run_name: str
    expected_matches: int
    records: tuple[AssemblyRecordReceipt, ...]
    complete: bool
    custody: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None
    session_id: str | None = None
    attempt_started_at: float | None = None
    receipt_observed_at: float | None = None
    error_stage: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "records", tuple(self.records))
        object.__setattr__(self, "custody", _freeze_json(self.custody))

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "run_name": self.run_name,
            "expected_matches": self.expected_matches,
            "record_count": len(self.records),
            "complete": self.complete,
            "records": [record.as_dict() for record in self.records],
            "provider_call_custody": _thaw_json(self.custody),
        }
        if self.error is not None:
            result["error"] = self.error
        if self.session_id is not None:
            result["session_id"] = self.session_id
        for name in ("attempt_started_at", "receipt_observed_at", "error_stage"):
            if getattr(self, name) is not None:
                result[name] = getattr(self, name)
        if self.attempt_started_at is not None:
            result["timing_basis"] = "local_wall_clock_observations_unix_seconds"
        return result


@dataclass(frozen=True)
class AssemblyExecution:
    plan_sha256: str
    runs: tuple[AssemblyRunExecution, ...]
    complete: bool
    cost_usd: float | None
    calls: int
    tokens: int
    by_player: Mapping[str, float]
    known_cost_usd: float = 0.0
    # Only the current executor opts in. Legacy in-memory values stay unversioned.
    schema_version: int | None = None
    usage_coverage: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "runs", tuple(self.runs))
        object.__setattr__(self, "by_player", MappingProxyType(dict(self.by_player)))
        if self.cost_usd is not None:
            object.__setattr__(self, "known_cost_usd", self.cost_usd)
        if self.schema_version is not None:
            if type(self.schema_version) is not int or self.schema_version != 1:
                raise ValueError("Unsupported AssemblyExecution schema_version")
            if any(
                not isinstance(run.session_id, str) or not run.session_id.strip()
                for run in self.runs
            ):
                raise ValueError("AssemblyExecution schema 1 requires session_id on every run")

    @property
    def records(self) -> tuple[Path, ...]:
        return tuple(record.path for run in self.runs for record in run.records)

    @property
    def provider_call_custody(self) -> dict[str, Any]:
        summaries = [{"run_name": run.run_name, **_thaw_json(run.custody)} for run in self.runs]
        return {
            "runs": summaries,
            "outcome_unknown": sum(
                int(run.custody.get("outcome_unknown") or 0) for run in self.runs
            ),
            "response_committed": sum(
                int(run.custody.get("response_committed") or 0) for run in self.runs
            ),
        }

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "plan_sha256": self.plan_sha256,
            "complete": self.complete,
            "runs": [run.as_dict() for run in self.runs],
            "provider_call_custody": self.provider_call_custody,
            "usage": {
                "cost_usd": self.cost_usd,
                **({"known_cost_usd": self.known_cost_usd} if self.cost_usd is None else {}),
                "calls": self.calls,
                "tokens": self.tokens,
                "by_player": dict(self.by_player),
            },
        }
        if self.schema_version is not None:
            result.update(schema_type="assembly_execution", schema_version=self.schema_version)
        if self.usage_coverage is not None:
            result["usage"]["coverage"] = _thaw_json(self.usage_coverage)
        return result


class AssemblyExecutionError(RuntimeError):
    """Raised with the best available receipt for a partial Assembly execution."""

    def __init__(self, message: str, execution: AssemblyExecution) -> None:
        self.execution = execution
        super().__init__(message)


@dataclass(frozen=True)
class PreparationReport:
    """Static check evidence, independently preservable before any play call."""

    prepared: PreparedAssembly | None
    diagnostics: tuple[ConfigurationDiagnostic, ...]
    inputs: Mapping[str, Any]
    configuration: Mapping[str, Any] | None
    observed_at: float = field(default_factory=time.time, compare=False)
    captured_sources: tuple[AssemblyArtifact, ...] = field(default=(), compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        object.__setattr__(self, "inputs", _freeze_json(self.inputs))
        object.__setattr__(self, "configuration", _freeze_json(self.configuration))
        object.__setattr__(self, "captured_sources", tuple(self.captured_sources))

    @property
    def ready(self) -> bool:
        return self.prepared is not None and not any(
            d.severity == "error" for d in self.diagnostics
        )

    def as_dict(self) -> dict[str, Any]:
        value = {
            "schema_version": 1,
            "schema_type": "assembly_preparation",
            "ready": self.ready,
            "assurance": "static_checks_only",
            "inputs": _thaw_json(self.inputs),
            "configuration": _thaw_json(self.configuration),
            "diagnostics": [item.as_dict() for item in self.diagnostics],
            "prepared": self.prepared.as_dict() if self.prepared is not None else None,
        }
        value["report_sha256"] = hashlib.sha256(canonical_bytes(value)).hexdigest()
        return value

    def source_bundle(self) -> dict[str, Any]:
        """Export observed inputs even when there is no executable plan."""
        return {
            "schema_type": "assembly_preparation_sources",
            "schema_version": 1,
            "report_sha256": self.as_dict()["report_sha256"],
            "artifacts": [artifact.as_source() for artifact in self.captured_sources],
        }

    @staticmethod
    def read_sources(
        value: Mapping[str, Any], *, source_bundle: Mapping[str, Any] | None = None
    ) -> tuple[AssemblyArtifact, ...]:
        """Read report-bound sources offline; identity alone never supplies content."""
        identity = {key: item for key, item in value.items() if key != "report_sha256"}
        if hashlib.sha256(canonical_bytes(identity)).hexdigest() != value["report_sha256"]:
            raise ValueError("Preparation report integrity mismatch")
        manifest = value["inputs"]["artifacts"]
        sources = {}
        if source_bundle is not None:
            if (
                source_bundle.get("schema_type") != "assembly_preparation_sources"
                or source_bundle.get("schema_version") != 1
                or source_bundle.get("report_sha256") != value["report_sha256"]
            ):
                raise ValueError("Preparation source bundle binding mismatch")
            entries = source_bundle["artifacts"]
            sources = {entry["path"]: entry for entry in entries}
            if (
                len(sources) != len(entries)
                or len(sources) != len(manifest)
                or set(sources) != {entry["path"] for entry in manifest}
            ):
                raise ValueError("Preparation source bundle manifest mismatch")
            for artifact in manifest:
                if any(
                    sources[artifact["path"]].get(key) != artifact[key]
                    for key in ("path", "sha256", "size")
                ):
                    raise ValueError("Preparation source bundle identity mismatch")
        return tuple(
            AssemblyArtifact(
                path=artifact["path"],
                sha256=artifact["sha256"],
                size=artifact["size"],
                content_base64=sources.get(artifact["path"], {}).get("content_base64"),
            )
            for artifact in manifest
        )


class AssemblyPreparationError(ValueError):
    """Blocked preparation, with all available diagnostics and source identity."""

    def __init__(self, report: PreparationReport) -> None:
        self.report = report
        super().__init__(
            "; ".join(
                f"{d.location}: {d.message}" for d in report.diagnostics if d.severity == "error"
            )
        )


def validate_assembly(
    entrypoint: str | Path,
    *,
    artifacts: Iterable[str | Path] = (),
    output_path: str | Path | None = None,
    session: SessionContext | None = None,
) -> PreparationReport:
    """Inspect trusted Python without constructing Players; optionally preserve the report."""
    report, _ = _inspect_assembly(entrypoint, artifacts=artifacts)
    if session is not None:
        session.preserve_preparation(report)
    if output_path is not None:
        _persist_preparation_report(Path(output_path), report)
    return report


def _inspect_assembly(
    entrypoint: str | Path, *, artifacts: Iterable[str | Path]
) -> tuple[PreparationReport, Assembly | None]:
    paths = tuple(artifacts)
    path = Path(entrypoint).resolve()
    captured_sources: list[AssemblyArtifact] = []
    source_failures: list[dict[str, str]] = []
    try:
        prepared, assembly = _load_and_prepare(
            path,
            artifacts=paths,
            captured_sources=captured_sources,
            source_failures=source_failures,
        )
    except Exception as exc:
        return (
            PreparationReport(
                None,
                tuple(exc.diagnostics if isinstance(exc, ConfigurationError) else ())
                + (
                    ConfigurationDiagnostic(
                        "assembly_load_failed",
                        "error",
                        "entrypoint",
                        f"{type(exc).__name__}: {exc}",
                    ),
                    ConfigurationDiagnostic(
                        "configuration_not_checked",
                        "info",
                        "assembly",
                        "Assembly unavailable; downstream configuration checks were not performed",
                        "not_checked",
                    ),
                ),
                {
                    "entrypoint": path.name,
                    "artifacts": [item.as_dict() for item in captured_sources],
                    "source_capture": {
                        "basis": "disk_snapshot_before_import",
                        "scope": "entrypoint_and_explicit_artifacts; undiscovered_templates_excluded",
                        "unavailable": source_failures,
                    },
                },
                None,
                captured_sources=tuple(captured_sources),
            ),
            None,
        )

    # Use the actual plan's captured inputs, rather than an earlier filesystem read.
    inputs: dict[str, Any] = {
        "entrypoint": prepared.entrypoint,
        "artifacts": [item.as_dict() for item in prepared.artifacts],
    }
    diagnostics = []
    sessions = []
    for index, run in enumerate(assembly.runs):
        location = f"assembly.runs[{index}]"
        diagnostics.extend(
            roster_diagnostics(
                run.session, [p.name for p in run.players], location=f"{location}.session"
            )
        )
        sessions.append(
            {
                "run_name": run.name,
                "values": session_snapshot(run.session),
                "origin": "session_object; explicit-versus-default origin not tracked",
            }
        )
        for player_index, factory in enumerate(run.players):
            player_location = f"{location}.players[{player_index}].kwargs"
            try:
                signature = inspect.signature(factory.player_type)
            except (ValueError, TypeError):
                diagnostics.append(
                    ConfigurationDiagnostic(
                        "constructor_signature_unavailable",
                        "info",
                        player_location,
                        "Constructor signature unavailable; validation deferred to construction",
                        "deferred",
                    )
                )
            else:
                try:
                    signature.bind(**dict(factory.kwargs))
                except TypeError as exc:
                    diagnostics.append(
                        ConfigurationDiagnostic(
                            "constructor_arguments", "error", player_location, str(exc)
                        )
                    )
        if type(run.game).get_player_order is not Game.get_player_order:
            diagnostics.append(
                ConfigurationDiagnostic(
                    "dynamic_player_order",
                    "info",
                    f"{location}.game.get_player_order",
                    "Custom hook was not called. Its result may delegate (None) or supply ordering; non-default Console policy with a returned order will block before handshake",
                    "deferred",
                )
            )
    if not any(d.severity == "error" for d in diagnostics):
        diagnostics.append(
            ConfigurationDiagnostic(
                "static_configuration",
                "info",
                "assembly",
                "Loaded composition, session/roster constraints and available constructor signatures checked",
                "passed",
            )
        )
    diagnostics.append(
        ConfigurationDiagnostic(
            "runtime_checks",
            "info",
            "assembly",
            "Player construction, Game setup/state, actual ordering, dynamic prompts and provider acceptance require runtime; factory defaults and provider-internal defaults are not resolved here",
            "deferred",
        )
    )
    configuration = {"assembly": _thaw_json(prepared.assembly), "sessions": sessions}
    blocked = any(d.severity == "error" for d in diagnostics)
    if blocked:
        inputs["source_capture"] = {
            "basis": "preparation_source_snapshot",
            "scope": "entrypoint_explicit_artifacts_and_discovered_file_templates",
            "unavailable": [],
        }
    return (
        PreparationReport(
            None if blocked else prepared,
            tuple(diagnostics),
            inputs,
            configuration,
            captured_sources=prepared.artifacts,
        ),
        assembly,
    )


def _persist_preparation_report(path: Path, report: PreparationReport) -> None:
    """One immutable file is the commit boundary; no second metadata transaction."""
    write_once(path, report.as_dict())


def prepare_assembly(
    entrypoint: str | Path,
    *,
    artifacts: Iterable[str | Path] = (),
    output_path: str | Path | None = None,
    session: SessionContext | None = None,
) -> PreparedAssembly:
    """Load and content-address a complete Assembly without creating Players."""

    report = validate_assembly(
        entrypoint, artifacts=artifacts, output_path=output_path, session=session
    )
    if not report.ready:
        raise AssemblyPreparationError(report)
    assert report.prepared is not None
    return report.prepared


def execute_prepared_assembly(
    entrypoint: str | Path,
    prepared: PreparedAssembly,
    *,
    output_root: str | Path,
    runtime_monitor_factory: Callable[[str], Iterable[Monitor]] | None = None,
    sessions: Mapping[str, SessionContext] | None = None,
    run_names: Sequence[str] = (),
) -> AssemblyExecution:
    """Reload and execute an Assembly only when its prepared identity still matches."""

    root = Path(output_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    receipt_path = root / _EXECUTION_RECEIPT_NAME
    if receipt_path.exists():
        raise ValueError(
            "Assembly output root already contains an execution receipt: " f"{receipt_path}"
        )
    declarations = prepared.assembly["runs"]
    contexts = dict(sessions or {})
    expected_names = tuple(run["name"] for run in declarations)
    selected_names = tuple(run_names) or expected_names
    if not selected_names or selected_names != tuple(
        name for name in expected_names if name in selected_names
    ):
        raise ValueError("Assembly run_names must be unique prepared names in original order")
    if set(contexts) - set(selected_names):
        raise ValueError("Supplied Sessions name runs absent from the selected Assembly runs")
    directories = [context.directory.resolve() for context in contexts.values()]
    if len(set(directories)) != len(directories) or len(
        {c.session_id for c in contexts.values()}
    ) != len(contexts):
        raise ValueError("Each AssemblyRun requires a distinct Session")
    for context in contexts.values():
        context.require_unused()
        if not context.directory.resolve().is_relative_to(root):
            raise ValueError("Supplied Session must be inside output_root")
    for index, declaration in enumerate(declarations, start=1):
        name = declaration["name"]
        if name not in selected_names:
            continue
        if name not in contexts:
            contexts[name] = SessionContext.reserve(root / f"{index:02d}_{_safe_run_name(name)}")
        contexts[name].preserve_plan(prepared)

    source_root = Path(entrypoint).resolve().parent
    expected_sources = {
        (source_root / artifact.path).resolve(): artifact.sha256 for artifact in prepared.artifacts
    }
    with (
        authored_source(source_root, expected_sources=expected_sources),
        execution_lock(Path(output_root).resolve()),
    ):
        return _execute_prepared_assembly(
            entrypoint,
            prepared,
            output_root=output_root,
            runtime_monitor_factory=runtime_monitor_factory,
            contexts=contexts,
            run_names=selected_names,
        )


def _execute_prepared_assembly(
    entrypoint: str | Path,
    prepared: PreparedAssembly,
    *,
    output_root: str | Path,
    runtime_monitor_factory: Callable[[str], Iterable[Monitor]] | None,
    contexts: Mapping[str, SessionContext],
    run_names: Sequence[str],
) -> AssemblyExecution:
    root = Path(output_root).resolve()
    receipt_path = root / _EXECUTION_RECEIPT_NAME
    _validate_prepared_assembly(prepared)
    source_root = Path(entrypoint).resolve().parent
    artifact_paths = [source_root / artifact.path for artifact in prepared.artifacts]
    report, assembly = _inspect_assembly(entrypoint, artifacts=artifact_paths)
    for name, context in contexts.items():
        context.preserve_preparation(report, run_name=name)
    if not report.ready:
        raise AssemblyPreparationError(report)
    current = report.prepared
    assert current is not None and assembly is not None
    if current.plan_sha256 != prepared.plan_sha256:
        raise ValueError(
            "Prepared AgentDeck assembly changed before execution: "
            f"expected {prepared.plan_sha256}, observed {current.plan_sha256}"
        )

    selected_names = tuple(run_names)
    # Bind every selected policy before any run can construct Players.
    for run in assembly.runs:
        if run.name not in selected_names:
            continue
        context = contexts[run.name]
        context.bind_configuration(replace(run.session, run_dir=str(context.directory.parent)))
    pending = {
        "schema_version": 1,
        "plan_sha256": prepared.plan_sha256,
        "run_names": list(selected_names),
    }
    write_execution_artifact(
        root / "assembly-pending.json",
        {**pending, "pending_sha256": execution_digest(pending)},
    )
    run_receipts: list[AssemblyRunExecution] = []
    for index, run in enumerate(assembly.runs, start=1):
        if run.name not in selected_names:
            continue
        context = contexts[run.name]
        attempt_started_at = time.time()
        stage = "dispatch_marker"
        error_stage = None
        results_count = 0
        failure: BaseException | None = None
        record_directory: Path | None = Path(context.record_directory)
        provider_call_journal: ProviderCallJournal | None = None
        try:
            marker = {
                "schema_version": 1,
                "plan_sha256": prepared.plan_sha256,
                "run_name": run.name,
                "run_index": index,
                "session_id": context.session_id,
                "session_path": context.directory.relative_to(root).as_posix(),
                "attempt_started_at": attempt_started_at,
                "prior_runs": [item.as_dict() for item in run_receipts],
            }
            write_execution_artifact(
                root / "dispatch" / f"{index:04d}.json",
                {
                    **marker,
                    "marker_sha256": execution_digest(marker),
                },
            )
            stage = "runtime_monitors"
            runtime_monitors = (
                list(runtime_monitor_factory(run.name))
                if runtime_monitor_factory is not None
                else []
            )
            stage = "plan_binding"
            context._bind_prepared_execution(current, run.name)
            stage = "activation"
            with AgentDeck(
                game=run.game,
                spectators=list(run.spectators) or None,
                session=context,
                runtime_monitors=runtime_monitors,
            ) as deck:
                provider_call_journal = deck.provider_call_journal
                stage = "player_construction"
                player_declarations = current.assembly["runs"][index - 1]["players"]
                players = [
                    factory._create_prepared(declaration, source_root)
                    for factory, declaration in zip(run.players, player_declarations)
                ]
                # Bind only this execution's Console; do not contaminate a reused Game.
                deck.console._prepared_configuration = {
                    "plan_sha256": prepared.plan_sha256,
                    "run_name": run.name,
                    "declaration": _thaw_json(current.assembly["runs"][index - 1]),
                }
                record_directory = Path(deck.session.record_directory)
                try:
                    stage = "play"
                    results = deck.play(players=players, matches=run.matches, seed=run.seed)
                finally:
                    deck.console._prepared_configuration = None
                results_count = len(results)
                if results.recording_health.get("status") != "complete":
                    error_stage = "recording_delivery"
                    failure = RuntimeError(
                        "Recording delivery incomplete: " + json.dumps(results.recording_health)
                    )
                stage = "closure"
        except (Exception, KeyboardInterrupt) as exc:
            failure = exc
            error_stage = error_stage or stage

        paths = (
            sorted(record_directory.glob("match_*.json"))
            if record_directory is not None and record_directory.exists()
            else []
        )
        try:
            records = _assembly_record_receipts(run.name, paths, root)
        except _RecordReceiptError as exc:
            records = exc.records
            failure = failure or exc
        except Exception as exc:
            records = ()
            if failure is None:
                error_stage = "record_receipts"
            failure = failure or exc

        indices = [record.match_index for record in records]
        if any(index >= run.matches for index in indices):
            failure = failure or ValueError("Assembly Record match slot is outside prepared scope")
        base_seed = run.seed if run.seed is not None else run.session.seed
        for record in records:
            if base_seed is not None:
                offset = (
                    record.match_index // 2
                    if run.session.pairing_policy == "paired_side_swap"
                    else record.match_index
                )
                if record.effective_seed != base_seed + offset:
                    failure = failure or ValueError(
                        "Assembly Record effective seed differs from prepared scope"
                    )

        # A failure Record resolves a batch slot but does not complete a Match.
        for record in records:
            match = json.loads(record.path.read_text(encoding="utf-8"))["metadata"]["match"]
            if match.get("outcome") in {"unavailable", "aborted", "execution_error"}:
                failure = failure or RuntimeError(
                    f"Match {record.match_id} (slot {record.match_index}) "
                    f"is {match['outcome']}: {match.get('abort_reason', 'unspecified')}"
                )

        custody = _provider_call_custody_summary(
            required_mode=run.session.provider_call_custody,
            journal=provider_call_journal,
            record_paths=[record.path for record in records],
        )

        complete = failure is None and results_count == run.matches and len(records) == run.matches
        if not complete:
            detail = (
                (str(failure) or type(failure).__name__)
                if failure is not None
                else (
                    f"expected {run.matches} canonical Records; "
                    f"observed results={results_count} records={len(records)}"
                )
            )
            run_receipts.append(
                AssemblyRunExecution(
                    run_name=run.name,
                    expected_matches=run.matches,
                    records=records,
                    complete=False,
                    custody=custody,
                    error=detail,
                    session_id=context.session_id,
                    attempt_started_at=attempt_started_at,
                    receipt_observed_at=time.time(),
                    error_stage=error_stage or "record_count_validation",
                )
            )
            partial = _assembly_execution(prepared.plan_sha256, run_receipts, complete=False)
            try:
                _persist_execution_receipt(receipt_path, partial)
            except Exception as receipt_error:
                raise AssemblyExecutionError(
                    f"Assembly partial receipt could not be written: {receipt_error}", partial
                ) from receipt_error
            error = AssemblyExecutionError(
                f"Assembly run {run.name!r} failed: {detail}",
                partial,
            )
            if failure is not None:
                raise error from failure
            raise error

        run_receipts.append(
            AssemblyRunExecution(
                run_name=run.name,
                expected_matches=run.matches,
                records=records,
                complete=True,
                custody=custody,
                session_id=context.session_id,
                attempt_started_at=attempt_started_at,
                receipt_observed_at=time.time(),
            )
        )

    execution = _assembly_execution(prepared.plan_sha256, run_receipts, complete=True)
    try:
        _persist_execution_receipt(receipt_path, execution)
    except Exception as receipt_error:
        raise AssemblyExecutionError(
            f"Assembly terminal receipt could not be written: {receipt_error}", execution
        ) from receipt_error
    return execution


def _persist_execution_receipt(path: Path, execution: AssemblyExecution) -> None:
    """Commit one terminal Assembly receipt before control returns downstream."""

    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(
                execution.as_dict(),
                stream,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    except FileExistsError as exc:
        raise ValueError(f"Assembly execution receipt already exists: {path}") from exc
    finally:
        temporary.unlink(missing_ok=True)


def _load_assembly_execution_payload(payload: Mapping[str, Any], root: Path) -> AssemblyExecution:
    """Verify persisted bindings against exact local Record bytes."""
    runs = []
    for value in payload["runs"]:
        paths = []
        for record in value["records"]:
            relative = record["path"]
            path = (root / relative).resolve()
            if not isinstance(relative, str) or "\\" in relative or not path.is_relative_to(root):
                raise ValueError("Assembly Record path escapes its execution root")
            paths.append(path)
        records = _assembly_record_receipts(value["run_name"], paths, root)
        if [record.as_dict() for record in records] != value["records"]:
            raise ValueError("Assembly Record bytes or bindings changed after execution")
        run = AssemblyRunExecution(
            run_name=value["run_name"],
            expected_matches=value["expected_matches"],
            records=records,
            complete=value["complete"],
            custody=value["provider_call_custody"],
            error=value.get("error"),
            session_id=value.get("session_id"),
            attempt_started_at=value.get("attempt_started_at"),
            receipt_observed_at=value.get("receipt_observed_at"),
            error_stage=value.get("error_stage"),
        )
        if run.as_dict() != value:
            raise ValueError("Assembly run receipt has inconsistent fields")
        runs.append(run)
    execution = _assembly_execution(
        payload["plan_sha256"],
        runs,
        complete=payload["complete"],
        schema_version=payload.get("schema_version"),
    )
    if "coverage" not in payload["usage"]:
        execution = replace(execution, usage_coverage=None)
    if execution.as_dict() != payload:
        raise ValueError("Assembly receipt has inconsistent aggregate fields")
    return execution


def _recover_assembly_execution(
    root: Path,
    prepared: PreparedAssembly,
    run_names: Sequence[str],
) -> AssemblyExecution:
    """Seal an interrupted Assembly from its durable dispatch frontier."""
    with execution_lock(root):
        terminal = root / _EXECUTION_RECEIPT_NAME
        if terminal.is_file():
            execution = _load_assembly_execution_payload(
                json.loads(terminal.read_text(encoding="utf-8")), root
            )
            if execution.plan_sha256 != prepared.plan_sha256:
                raise ValueError("Assembly recovery prepared identity differs")
            return execution
        pending_path = root / "assembly-pending.json"
        if not pending_path.is_file():
            raise ValueError("Started Assembly is missing its durable pending descriptor")
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
        expected = {
            "schema_version": 1,
            "plan_sha256": prepared.plan_sha256,
            "run_names": list(run_names),
        }
        if pending != {**expected, "pending_sha256": execution_digest(expected)}:
            raise ValueError("Assembly pending descriptor changed or has mismatched scope")
        planned = {
            run["name"]: (index, run)
            for index, run in enumerate(prepared.assembly["runs"], start=1)
        }
        markers = sorted((root / "dispatch").glob("*.json"))
        if not markers:
            raise ValueError(
                "Started Assembly has no intact dispatch frontier; recovery is blocked"
            )
        runs: list[AssemblyRunExecution] = []
        for position, path in enumerate(markers):
            marker = json.loads(path.read_text(encoding="utf-8"))
            digest = marker.pop("marker_sha256", None)
            if digest != execution_digest(marker) or position >= len(run_names):
                raise ValueError("Assembly dispatch marker identity/frontier is invalid")
            name = run_names[position]
            index, description = planned[name]
            if (
                marker.get("plan_sha256"),
                marker.get("run_name"),
                marker.get("run_index"),
                path.name,
            ) != (prepared.plan_sha256, name, index, f"{index:04d}.json"):
                raise ValueError("Assembly dispatch markers do not match prepared run order")
            # Each new dispatch binds all earlier completed run receipts.
            prior = marker.get("prior_runs")
            if not isinstance(prior, list) or len(prior) != position:
                raise ValueError("Assembly dispatch frontier is missing prior run receipts")
            if position:
                # Usage is recalculated below, while exact per-run bindings are verified here.
                loaded_runs = []
                for old in prior:
                    records = _assembly_record_receipts(
                        old["run_name"],
                        [(root / item["path"]).resolve() for item in old["records"]],
                        root,
                    )
                    loaded = AssemblyRunExecution(
                        run_name=old["run_name"],
                        expected_matches=old["expected_matches"],
                        records=records,
                        complete=old["complete"],
                        custody=old["provider_call_custody"],
                        error=old.get("error"),
                        session_id=old.get("session_id"),
                        attempt_started_at=old.get("attempt_started_at"),
                        receipt_observed_at=old.get("receipt_observed_at"),
                        error_stage=old.get("error_stage"),
                    )
                    if loaded.as_dict() != old or not loaded.complete:
                        raise ValueError("Assembly prior completed run receipt changed")
                    loaded_runs.append(loaded)
                if [run.run_name for run in loaded_runs] != list(run_names[:position]):
                    raise ValueError("Assembly prior run names changed")
                runs = loaded_runs
            run_dir = root / f"{index:02d}_{_safe_run_name(name)}"
            session_id = marker.get("session_id")
            if session_id is not None:
                session_path = marker.get("session_path")
                if not isinstance(session_path, str):
                    raise ValueError("Assembly dispatch marker lacks its Session path")
                session_dir = (root / session_path).resolve()
                if not session_dir.is_relative_to(root) or session_dir.name != session_id:
                    raise ValueError("Assembly dispatch Session path or identity changed")
                identity = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
                if identity.get("session_id") != session_id:
                    raise ValueError("Assembly dispatch Session identity changed")
                run_dir = session_dir
            records = _assembly_record_receipts(
                name, sorted(run_dir.glob("**/records/match_*.json")), root
            )
            custody = inspect_provider_call_custody(run_dir)
            custody.pop("usage", None)
            custody["required"] = description["session"].get("provider_call_custody", "volatile")
            if custody["required"] != "durable" or not any(run_dir.glob("**/provider_calls")):
                custody["effective"] = None
                custody["availability"] = "unavailable_after_interruption"
                extra = custody["known_unincorporated_usage"]
                extra["known_cost_usd"] = extra.get("known_cost_usd", extra["cost_usd"])
                extra["cost_usd"] = None
            runs.append(
                AssemblyRunExecution(
                    run_name=name,
                    expected_matches=description["matches"],
                    records=records,
                    complete=False,
                    custody=custody,
                    error="Recovered interrupted run; every slot remains attempted and immutable",
                    session_id=session_id,
                    attempt_started_at=marker.get("attempt_started_at"),
                    receipt_observed_at=time.time(),
                    error_stage="interrupted",
                )
            )
        attempted = {run.run_name for run in runs}
        for name in run_names:
            index, _ = planned[name]
            run_dir = root / f"{index:02d}_{_safe_run_name(name)}"
            if name not in attempted and any(
                any(run_dir.glob(pattern))
                for pattern in (
                    "**/activation.json",
                    "**/records/match_*.json",
                    "**/provider_calls/*",
                )
            ):
                raise ValueError(f"Assembly run {name!r} has output but no dispatch marker")
        execution = _assembly_execution(
            prepared.plan_sha256,
            runs,
            complete=False,
            schema_version=1 if all(run.session_id is not None for run in runs) else None,
        )
        _persist_execution_receipt(terminal, execution)
        return execution


def _load_and_prepare(
    entrypoint: str | Path,
    *,
    artifacts: Iterable[str | Path],
    captured_sources: list[AssemblyArtifact],
    source_failures: list[dict[str, str]],
) -> tuple[PreparedAssembly, Assembly]:
    with authored_source(Path(entrypoint).resolve().parent):
        return _load_and_prepare_unlocked(
            entrypoint,
            artifacts=artifacts,
            captured_sources=captured_sources,
            source_failures=source_failures,
        )


def _load_and_prepare_unlocked(
    entrypoint: str | Path,
    *,
    artifacts: Iterable[str | Path],
    captured_sources: list[AssemblyArtifact],
    source_failures: list[dict[str, str]],
) -> tuple[PreparedAssembly, Assembly]:
    path = Path(entrypoint).resolve()
    source_root = path.parent
    declared = {path}
    errors = []

    def unavailable(source, exc):
        errors.append(exc)
        source_failures.append(
            {"path": str(source), "error_type": type(exc).__name__, "message": str(exc)}
        )

    for artifact in artifacts:
        try:
            declared.add(_resolve_source_artifact(source_root, Path(artifact)))
        except (OSError, ValueError, RuntimeError) as exc:
            unavailable(artifact, exc)
    for source in sorted(declared):
        try:
            captured_sources.append(_artifact_identity(source, source_root))
        except (OSError, ValueError) as exc:
            unavailable(source.relative_to(source_root), exc)
    if errors:
        raise errors[0]  # Preserve readable inputs, but never import an incomplete declaration.
    identities = tuple(captured_sources)
    entrypoint_identity = next(
        identity
        for identity in identities
        if identity.path == path.relative_to(source_root).as_posix()
    )
    expected_sources = {
        (source_root / artifact.path).resolve(): artifact.sha256 for artifact in identities
    }
    with authored_source(source_root, expected_sources=expected_sources):
        module_name = f"agentdeck_assembly_{entrypoint_identity.sha256[:24]}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ValueError(f"AgentDeck could not load assembly entrypoint: {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            # Execute the exact source bytes that were identified, even when an
            # existing timestamp-based .pyc cache would otherwise appear current.
            source_bytes = path.read_bytes()
            if hashlib.sha256(source_bytes).hexdigest() != entrypoint_identity.sha256:
                raise ValueError("Assembly source identity changed during loading")
            exec(compile(source_bytes, str(path), "exec"), module.__dict__)
            factory = getattr(module, "create_assembly", None)
            if not callable(factory):
                raise ValueError("AgentDeck assembly entrypoint must export create_assembly()")
            assembly = factory()
            if not isinstance(assembly, Assembly):
                raise ValueError("create_assembly() must return agentdeck.Assembly")
            descriptor = assembly.describe(source_root=source_root)
            if identities != tuple(
                _artifact_identity(artifact, source_root) for artifact in sorted(declared)
            ):
                raise ValueError("Assembly source artifacts changed during preparation")
            # Auto-preserve only the public file-template inputs, not arbitrary Python paths.
            by_path = {item.path: item for item in identities}
            for run in descriptor["runs"]:
                for player in run["players"]:
                    for source in player.get("template_sources", {}).values():
                        identity = AssemblyArtifact(
                            source["path"],
                            source["sha256"],
                            source["size_bytes"],
                            base64.b64encode(source["content_utf8"].encode("utf-8")).decode(
                                "ascii"
                            ),
                        )
                        if identity != _artifact_identity(source_root / identity.path, source_root):
                            raise ValueError("Template source changed during preparation")
                        if identity.path in by_path and by_path[identity.path] != identity:
                            raise ValueError("Declared template source changed during preparation")
                        by_path[identity.path] = identity
            identities = tuple(by_path[key] for key in sorted(by_path))
            _bind_prepared_game_versions(assembly, descriptor)
            engine_version = _engine_version()
            payload = {
                "schema_version": 1,
                "engine": "agentdeck",
                "engine_version": engine_version,
                "entrypoint": path.relative_to(source_root).as_posix(),
                "artifacts": [artifact.as_dict() for artifact in identities],
                "assembly": descriptor,
            }
            canonical = json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            prepared = PreparedAssembly(
                schema_version=1,
                engine="agentdeck",
                engine_version=engine_version,
                entrypoint=path.relative_to(source_root).as_posix(),
                artifacts=identities,
                assembly=descriptor,
                plan_sha256=hashlib.sha256(canonical).hexdigest(),
            )
            return prepared, assembly
        finally:
            sys.modules.pop(module_name, None)


def _bind_prepared_game_versions(
    assembly: Assembly,
    descriptor: Mapping[str, Any],
) -> None:
    """Keep the prepared Game identity available after source modules unload."""

    described_runs = descriptor.get("runs")
    if not isinstance(described_runs, list) or len(described_runs) != len(assembly.runs):
        raise ValueError("Prepared Assembly Game identities do not match its runs")
    for run, described_run in zip(assembly.runs, described_runs):
        game_version = described_run.get("game", {}).get("version")
        if not isinstance(game_version, Mapping):
            raise ValueError(f"Assembly run {run.name!r} has no prepared Game identity")
        setattr(
            run.game,
            "_agentdeck_prepared_game_version",
            copy.deepcopy(dict(game_version)),
        )


def _resolve_source_artifact(source_root: Path, path: Path) -> Path:
    resolved = path.resolve() if path.is_absolute() else (source_root / path).resolve()
    if not resolved.is_relative_to(source_root):
        raise ValueError("AgentDeck assembly artifacts must be inside the entrypoint directory")
    return resolved


def _credential_locations(value: Any, location: str) -> set[str]:
    found: set[str] = set()
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_text = str(key)
            child = f"{location}.{key_text}"
            if key_text.strip().lower() in _CREDENTIAL_KEYS:
                found.add(child)
            found.update(_credential_locations(item, child))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found.update(_credential_locations(item, f"{location}[{index}]"))
    return found


def _artifact_identity(path: Path, source_root: Path) -> AssemblyArtifact:
    if not path.is_file():
        raise ValueError(f"AgentDeck assembly artifact is missing: {path}")
    payload = path.read_bytes()
    return AssemblyArtifact(
        path=path.relative_to(source_root).as_posix(),
        sha256=hashlib.sha256(payload).hexdigest(),
        size=len(payload),
        content_base64=base64.b64encode(payload).decode("ascii"),
    )


def _class_identity(value: type[Any]) -> dict[str, str]:
    return {"module": value.__module__, "name": value.__qualname__}


def _describe_value(value: Any, location: str) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if value != value or value in {float("inf"), float("-inf")}:
            raise ValueError(f"AgentDeck assembly contains a non-finite float at {location}")
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, type):
        return {"class": _class_identity(value)}
    if callable(value):
        raise ValueError(f"AgentDeck assembly callable at {location} is not describable")
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ValueError(f"AgentDeck assembly mapping keys must be strings at {location}")
        return {
            str(key): _describe_value(item, f"{location}.{key}")
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_describe_value(item, f"{location}[{index}]") for index, item in enumerate(value)]
    if is_dataclass(value) and not isinstance(value, type):
        return {
            "type": _class_identity(value.__class__),
            "fields": _describe_value(asdict(value), f"{location}.fields"),
        }
    describe = getattr(value, "describe", None)
    if callable(describe):
        return {
            "type": _class_identity(value.__class__),
            "configuration": _describe_value(describe(), f"{location}.describe"),
        }
    if not hasattr(value, "__dict__"):
        raise ValueError(
            f"AgentDeck assembly value at {location} is not describable: {type(value).__name__}"
        )
    state = {
        key: item
        for key, item in vars(value).items()
        if not key.startswith("_") and not callable(item)
    }
    if state:
        return {
            "type": _class_identity(value.__class__),
            "configuration": _describe_value(state, f"{location}.state"),
        }
    if hasattr(value, "__class__"):
        return {"type": _class_identity(value.__class__)}
    raise ValueError(
        f"AgentDeck assembly value at {location} is not describable: {type(value).__name__}"
    )


def _freeze_json(value: Any) -> Any:
    """Return a deeply immutable representation of one JSON-compatible value."""

    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze_json(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    """Return a detached mutable JSON representation for serialization."""

    if isinstance(value, Mapping):
        return {str(key): _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


def _safe_run_name(name: str) -> str:
    value = _SAFE_RUN_NAME.sub("_", name.strip()).strip("._")
    if not value:
        raise ValueError(f"Assembly run name has no safe output representation: {name!r}")
    return value[:80]


def _engine_version() -> str:
    try:
        from agentdeck import __version__

        return str(__version__)
    except (ImportError, AttributeError):
        return "unknown"


class _RecordReceiptError(ValueError):
    def __init__(self, message: str, records: tuple[AssemblyRecordReceipt, ...]):
        self.records = records
        super().__init__(message)


def _assembly_record_receipts(
    run_name: str,
    paths: Sequence[Path],
    output_root: Path,
) -> tuple[AssemblyRecordReceipt, ...]:
    receipts: list[AssemblyRecordReceipt] = []
    seen_indices: set[int] = set()
    seen_match_ids: set[str] = set()
    failures: list[str] = []
    for path in paths:
        try:
            payload_bytes = path.read_bytes()
            payload = json.loads(payload_bytes)
            metadata = payload.get("metadata")
            context = metadata.get("context") if isinstance(metadata, Mapping) else None
            match = metadata.get("match") if isinstance(metadata, Mapping) else None
            if not isinstance(match, Mapping):
                raise ValueError(f"canonical Record {path.name!r} has no valid Match metadata")
            match_index = context.get("match_index") if isinstance(context, Mapping) else None
            match_id = payload.get("match_id")
            effective_seed = payload.get("seed")
            if not isinstance(match_index, int) or isinstance(match_index, bool) or match_index < 0:
                raise ValueError(f"canonical Record {path.name!r} has no valid match slot")
            if not isinstance(match_id, str) or not match_id:
                raise ValueError(f"canonical Record {path.name!r} has no valid match_id")
            if not isinstance(effective_seed, int) or isinstance(effective_seed, bool):
                raise ValueError(f"canonical Record {path.name!r} has no valid effective seed")
            if match_index in seen_indices:
                raise ValueError(
                    f"Assembly run {run_name!r} emitted duplicate match slot {match_index}"
                )
            if match_id in seen_match_ids:
                raise ValueError(
                    f"Assembly run {run_name!r} emitted duplicate match_id {match_id!r}"
                )
            seen_indices.add(match_index)
            seen_match_ids.add(match_id)
            resolved = path.resolve()
            receipts.append(
                AssemblyRecordReceipt(
                    run_name=run_name,
                    match_index=match_index,
                    effective_seed=effective_seed,
                    match_id=match_id,
                    record_sha256=hashlib.sha256(payload_bytes).hexdigest(),
                    path=resolved,
                    relative_path=resolved.relative_to(output_root).as_posix(),
                )
            )
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            failures.append(f"{path.name}: {exc}")
    receipts.sort(key=lambda receipt: receipt.match_index)
    if failures:
        raise _RecordReceiptError("; ".join(failures), tuple(receipts))
    return tuple(receipts)


def _assembly_execution(
    plan_sha256: str,
    runs: Sequence[AssemblyRunExecution],
    *,
    complete: bool,
    schema_version: int | None = 1,
) -> AssemblyExecution:
    paths = [record.path for run in runs for record in run.records]
    usage = _usage_from_records(paths)
    from .usage import UsageAccumulator, combine_coverage

    coverages = [usage["coverage"]]
    if not complete:
        # Missing/failed delivery is not an observed empty execution. Known
        # subtotals remain useful; an incomplete receipt cannot certify a total.
        coverages.append(UsageAccumulator().summary(complete=False))
    for run in runs:
        if run.custody.get("unincorporated_coverage") is not None:
            coverages.append(run.custody["unincorporated_coverage"])
        _merge_custody_usage(usage, run.custody)
    return AssemblyExecution(
        plan_sha256=plan_sha256,
        runs=tuple(runs),
        complete=complete,
        cost_usd=usage["cost_usd"],
        calls=usage["calls"],
        tokens=usage["tokens"],
        by_player=usage["by_player"],
        known_cost_usd=usage.get("known_cost_usd", usage["cost_usd"]),
        schema_version=schema_version,
        usage_coverage=combine_coverage(coverages),
    )


def _usage_from_records(paths: Sequence[Path]) -> dict[str, Any]:
    from .usage import combine_coverage, record_coverage

    cost = 0.0
    cost_available = True
    calls = 0
    tokens = 0
    by_player: dict[str, float] = {}
    coverages = []
    seen_hashes = set()
    for path in dict.fromkeys(paths):
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        payload = json.loads(raw)
        coverages.append(record_coverage(payload))
        metadata = payload.get("metadata") or {}
        match = metadata.get("match") or {}
        if match.get("cost") is None or match.get("cost_status") == "unavailable":
            cost_available = False
            cost += float(match.get("known_cost_usd") or 0.0)
        else:
            cost += float(match["cost"])
        for name, amount in _record_known_player_costs(match).items():
            by_player[name] = by_player.get(name, 0.0) + amount
        summary = payload.get("api_usage_summary") or {}
        calls += int(summary.get("total_calls") or 0)
        total = summary.get("total_tokens")
        if total is None:
            total = summary.get("known_total_tokens")
        if total is None and summary.get("total_calls"):
            # Historical Records may predate the known subtotal. Recover it with
            # the Recorder's original event shapes, validation and call-ID deduplication.
            aggregate = APIUsageTracker()
            for event in payload.get("events", ()):
                if event.get("type") in (
                    "gameplay",
                    "player_handshake_complete",
                    "player_handshake_abort",
                    "player_action_parse_failed",
                    "player_conclusion",
                ):
                    aggregate.record_payload(event.get("data"))
            aggregate.record_payload(match.get("failed_provider_response"))
            total = aggregate.known_total_tokens
        tokens += int(total or 0)
    return {
        "cost_usd": cost if cost_available else None,
        **({"known_cost_usd": cost} if not cost_available else {}),
        "calls": calls,
        "tokens": tokens,
        "by_player": by_player,
        "coverage": combine_coverage(coverages),
    }


def _record_known_player_costs(match: Mapping[str, Any]) -> dict[str, float]:
    """Receipt per-Player amounts are known usage, never uncertain totals (AS17)."""

    totals = match.get("player_costs") or {}
    known = match.get("player_known_costs") or {}
    return {
        str(name): float(totals[name] if totals.get(name) is not None else known.get(name) or 0.0)
        for name in dict.fromkeys((*totals, *known))
    }


def _merge_custody_usage(usage: dict[str, Any], custody: Mapping[str, Any]) -> None:
    """Add only committed responses not already represented by Records."""

    extra = custody.get("known_unincorporated_usage") or _empty_usage()
    known_cost = usage.get("known_cost_usd", usage["cost_usd"]) + extra.get(
        "known_cost_usd", extra["cost_usd"]
    )
    if usage["cost_usd"] is None or extra["cost_usd"] is None or custody.get("outcome_unknown"):
        usage["cost_usd"] = None
        usage["known_cost_usd"] = known_cost
    else:
        usage["cost_usd"] = known_cost
    usage["calls"] += int(extra.get("calls") or 0)
    usage["tokens"] += int(extra.get("tokens") or 0)
    for name, amount in (extra.get("by_player") or {}).items():
        usage["by_player"][str(name)] = usage["by_player"].get(str(name), 0.0) + float(amount)


def inspect_provider_call_custody(output_root: str | Path) -> dict[str, Any]:
    """Inspect durable call custody after an execution process stopped."""

    root = Path(output_root).resolve()
    record_paths = sorted(root.glob("**/records/match_*.json"))
    entries: list[dict[str, Any]] = []
    for directory in sorted(root.glob("**/provider_calls")):
        if directory.is_dir():
            entries.extend(FilesystemProviderCallJournal(directory).entries())
    summary = _provider_call_custody_summary_from_entries(
        required_mode="durable",
        effective={
            "mode": "durable",
            "backend": "filesystem",
            "process_restart_recovery": True,
        },
        entries=entries,
        record_paths=record_paths,
    )
    usage = _usage_from_records(record_paths)
    from .usage import UsageAccumulator, combine_coverage

    coverages = [usage["coverage"], summary["unincorporated_coverage"]]
    if not record_paths and not entries:
        coverages.append(UsageAccumulator().summary(complete=False))
    receipt_path = root / _EXECUTION_RECEIPT_NAME
    if receipt_path.is_file():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if receipt.get("complete") is False:
            coverages.append(UsageAccumulator().summary(complete=False))
    usage["coverage"] = combine_coverage(coverages)
    _merge_custody_usage(usage, summary)
    return {**summary, "usage": usage}


def _provider_call_custody_summary(
    *,
    required_mode: str,
    journal: ProviderCallJournal | None,
    record_paths: Sequence[Path],
) -> dict[str, Any]:
    if journal is None:
        return {
            "required": required_mode,
            "effective": None,
            "attempts": 0,
            "response_committed": 0,
            "outcome_unknown": 0,
            "known_unincorporated_usage": _empty_usage(),
        }
    return _provider_call_custody_summary_from_entries(
        required_mode=required_mode,
        effective=journal.describe(),
        entries=journal.entries(),
        record_paths=record_paths,
    )


def _provider_call_custody_summary_from_entries(
    *,
    required_mode: str,
    effective: Mapping[str, Any],
    entries: Sequence[Mapping[str, Any]],
    record_paths: Sequence[Path],
) -> dict[str, Any]:
    from .usage import UsageAccumulator, journal_coverage

    incorporated_keys: set[tuple] = set()
    for path in record_paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        accumulator = UsageAccumulator()
        for event in payload.get("events", []):
            accumulator.observe(event.get("data"), match_id=payload.get("match_id"))
        accumulator.observe(
            ((payload.get("metadata") or {}).get("match") or {}).get("failed_provider_response"),
            match_id=payload.get("match_id"),
        )
        incorporated_keys.update(accumulator.calls)
    # Historical Records may omit Match identity in both Record and call.
    # Bind only an unambiguous journal identity; scoped modern calls stay distinct.
    for observed in tuple(incorporated_keys):
        if len(observed) != 3 or observed[0] is not None:
            continue
        candidates = {
            (
                (entry.get("intent") or {}).get("match_id"),
                str((entry.get("intent") or {}).get("player")),
                entry.get("call_id"),
            )
            for entry in entries
            if entry.get("call_id") == observed[2]
            and str((entry.get("intent") or {}).get("player")) == observed[1]
        }
        if len(candidates) == 1:
            incorporated_keys.update(candidates)
    response_entries = [entry for entry in entries if entry.get("state") == "response_committed"]
    unknown = [
        entry
        for entry in entries
        if entry.get("state") == "dispatch_started"
        or (entry.get("state") == "attempt_failed" and entry.get("provider_outcome") == "unknown")
    ]
    extra = _empty_usage()
    cost_available = True
    # A terminal error Record can include paid cost before the corresponding
    # gameplay event exists. Its aggregate player ledger already covers that
    # money, while call/token counts still need the journal-only response.
    credited_cost: dict[tuple[str, str], float] = {}
    for path in record_paths:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not record.get("match_id"):
            continue
        match = (record.get("metadata") or {}).get("match") or {}
        for name, amount in _record_known_player_costs(match).items():
            credited_cost[(record["match_id"], name)] = amount
    deducted: set[tuple] = set()
    for entry in response_entries:
        call_id = str(entry.get("call_id") or "")
        intent = entry.get("intent") or {}
        call_key = (intent.get("match_id"), str(intent.get("player")), call_id)
        if call_key not in incorporated_keys or call_key in deducted:
            continue
        deducted.add(call_key)
        key = (str(intent.get("match_id") or ""), str(intent.get("player") or "unknown"))
        usage = (entry.get("result") or {}).get("usage_info") or {}
        credited_cost[key] = max(0.0, credited_cost.get(key, 0.0) - known_usage_cost(usage))
    seen: set[tuple] = set()
    for entry in response_entries:
        call_id = str(entry.get("call_id") or "")
        intent = entry.get("intent") or {}
        call_key = (intent.get("match_id"), str(intent.get("player")), call_id)
        if not call_id or call_key in incorporated_keys or call_key in seen:
            continue
        seen.add(call_key)
        result = entry.get("result") or {}
        usage = result.get("usage_info") or {}
        player = str((entry.get("intent") or {}).get("player") or "unknown")
        if usage.get("cost") is None:
            cost_available = False
        key = (str((entry.get("intent") or {}).get("match_id") or ""), player)
        cost = known_usage_cost(usage)
        covered = min(cost, credited_cost.get(key, 0.0))
        credited_cost[key] = credited_cost.get(key, 0.0) - covered
        uncounted_cost = cost - covered
        extra["cost_usd"] += uncounted_cost
        extra["calls"] += 1
        extra["tokens"] += known_usage_tokens(usage)
        extra["by_player"][player] = extra["by_player"].get(player, 0.0) + uncounted_cost
    if not cost_available:
        extra["known_cost_usd"] = extra["cost_usd"]
        extra["cost_usd"] = None
    return {
        "required": required_mode,
        "effective": dict(effective),
        "attempts": len(entries),
        "response_committed": len(response_entries),
        "outcome_unknown": len(unknown),
        "known_unincorporated_usage": extra,
        "unincorporated_coverage": journal_coverage(entries, excluded=incorporated_keys),
    }


def _empty_usage() -> dict[str, Any]:
    return {"cost_usd": 0.0, "calls": 0, "tokens": 0, "by_player": {}}


__all__ = [
    "Assembly",
    "AssemblyArtifact",
    "AssemblyExecution",
    "AssemblyExecutionError",
    "AssemblyRecordReceipt",
    "AssemblyRun",
    "AssemblyRunExecution",
    "PlayerFactory",
    "PreparedAssembly",
    "execute_prepared_assembly",
    "inspect_provider_call_custody",
    "prepare_assembly",
]
