"""Reference-local source locks; never substitute for a Research artifact identity.

Python's version is excluded from the default acceptance projection. An explicit
current-environment check may additionally compare against the baseline AgentDeck
version, while retaining actual full Research and execution identities.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from agentdeck.research._canonical import sha256_json


def measure_sources(measure: Any) -> str:
    payload = measure.as_dict()
    del payload["measure_sha256"]
    del payload["material_environment_sha256"]
    del payload["material_environment"]["python"]
    return sha256_json(payload)


def profile_sources(profile: Any) -> str:
    payload = profile.as_dict()
    del payload["profile_sha256"]
    for item in payload["operationalizations"]:
        item["measure_sha256"] = measure_sources(profile.prepared_measures[item["id"]])
    return sha256_json(payload)


def verify_sources(
    probe_path: Path,
    profiles: Mapping[str, Any],
    measures: Mapping[str, Any],
    *,
    current_environment: bool = False,
) -> dict[str, Any]:
    """Check reviewed sources and return current, environment-specific provenance."""

    lock_path = probe_path.parent / "source-lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if lock.get("schema_version") != 1:
        raise ValueError("Reference source lock schema_version must equal 1")
    if lock["probe_sha256"] != hashlib.sha256(probe_path.read_bytes()).hexdigest():
        raise ValueError("Reference source lock belongs to a different frozen probe")
    resolved: dict[str, Any] = {
        "source_lock_sha256": sha256_json(lock),
        "verification_mode": "current_environment" if current_environment else "strict",
    }
    compared_measures = measures
    compared_profiles = profiles
    if current_environment:
        from agentdeck import __version__

        # Only actual current environments may use this explicit comparison mode.
        # A caller-supplied, invented environment is never treated as an upgrade.
        if any(
            item.material_environment.get("agentdeck") != __version__ for item in measures.values()
        ):
            raise ValueError(
                "Reference measures sources changed: invalid current AgentDeck environment"
            )

        def project_measure(item):
            if item.material_environment.get("agentdeck") != __version__:
                raise ValueError(
                    "Reference measures sources changed: invalid current AgentDeck environment"
                )
            if item.id not in lock["measures"]:
                raise ValueError(f"Reference measures sources changed: {item.id}")
            return replace(
                item,
                material_environment={
                    **dict(item.material_environment),
                    "agentdeck": lock["measures"][item.id]["material_environment"]["agentdeck"],
                },
            )

        compared_measures = {name: project_measure(item) for name, item in measures.items()}
        compared_profiles = {
            name: replace(
                profile,
                prepared_measures={
                    operation: project_measure(measure)
                    for operation, measure in profile.prepared_measures.items()
                },
            )
            for name, profile in profiles.items()
        }
    for kind, current, project, identity_key in (
        ("profiles", profiles, profile_sources, "profile_sha256"),
        ("measures", measures, measure_sources, "measure_sha256"),
    ):
        if set(current) != set(lock[kind]):
            raise ValueError(f"Reference {kind} selection changed")
        resolved[kind] = {}
        for name, prepared in current.items():
            comparison = compared_profiles[name] if kind == "profiles" else compared_measures[name]
            if project(comparison) != lock[kind][name]["sources_sha256"]:
                raise ValueError(f"Reference {kind} sources changed: {name}")
            resolved[kind][name] = {identity_key: getattr(prepared, identity_key)}
            if kind == "measures":
                resolved[kind][name]["material_environment"] = dict(prepared.material_environment)
                resolved[kind][name][
                    "material_environment_sha256"
                ] = prepared.material_environment_sha256
    return resolved


def verify_study_sources(
    study: Any,
    expected_plan: str,
    probe_path: Path,
    *,
    current_environment: bool = False,
) -> dict[str, Any]:
    """Compare a frozen plan without changing the actual PreparedStudy identity.

    The projected hash is solely a reference-local comparison to prove that an
    engine-version change accounts for the plan difference. Never execute it.
    """
    from agentdeck import __version__

    lock = json.loads((probe_path.parent / "source-lock.json").read_text(encoding="utf-8"))
    baseline_versions = {
        item["material_environment"]["agentdeck"] for item in lock["measures"].values()
    }
    if len(baseline_versions) != 1:
        raise ValueError("Reference source lock must identify one baseline AgentDeck version")
    baseline_version = next(iter(baseline_versions))
    versions = {group.prepared_assembly.engine_version for group in study.execution_groups}
    observed = study.plan_sha256
    if current_environment:
        if versions != {__version__}:
            raise ValueError("Reference Study has an invalid current AgentDeck environment")
        # Public prepared-plan payloads retain all source/configuration fields.
        # Only the declared engine version and its derived hashes are projected.
        payload = study.as_dict()
        for key in ("plan_sha256", "total_matches", "provider_requirements"):
            del payload[key]
        for group in payload["execution_groups"]:
            assembly = group["prepared_assembly"]
            assembly["engine_version"] = baseline_version
            identity = {
                key: value
                for key, value in assembly.items()
                if key not in ("plan_sha256", "total_matches", "provider_requirements")
            }
            assembly["plan_sha256"] = sha256_json(identity)
        observed = sha256_json(payload)
    if observed != expected_plan:
        guidance = (
            "; --current-environment explicitly permits engine-version comparison while retaining current identities"
            if not current_environment and versions != {baseline_version}
            else ""
        )
        raise ValueError(
            f"Study plan changed: expected {expected_plan!r}, observed {observed!r}{guidance}"
        )
    return {
        "verification_mode": "current_environment" if current_environment else "strict",
        "baseline_engine_version": baseline_version,
        "current_engine_versions": sorted(versions),
        "baseline_plan_sha256": expected_plan,
        "current_plan_sha256": study.plan_sha256,
        "comparison_plan_sha256": observed,
    }
