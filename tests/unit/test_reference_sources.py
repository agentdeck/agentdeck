"""Explicit environment comparisons never weaken actual Research identities."""

import importlib
import json
from collections import namedtuple
from dataclasses import replace
from pathlib import Path

import pytest

from agentdeck import __version__, prepare_game_research_profile, prepare_study
from scripts.reference_sources import (
    measure_sources,
    profile_sources,
    verify_sources,
    verify_study_sources,
)

ROOT = Path(__file__).resolve().parents[2]
STUDY = ROOT / "research/2026-04-27-agentic-edge-strategy-stack"
PROFILE = STUDY / "fixed-damage-research-profile.yaml"
PROBE = None


@pytest.fixture(autouse=True)
def temporary_source_lock(tmp_path, monkeypatch):
    """Test generic source-lock contracts with temporary pins over the retained Study."""
    import hashlib
    import sys

    profile = prepare_game_research_profile(PROFILE)
    measures = {item.id: item for item in profile.prepared_measures.values()}
    probe = tmp_path / "probe.yaml"
    probe.write_text("schema_version: 1\n", encoding="utf-8")
    lock = {
        "schema_version": 1,
        "probe_sha256": hashlib.sha256(probe.read_bytes()).hexdigest(),
        "profiles": {
            profile.profile.id: {
                "profile_sha256": profile.profile_sha256,
                "sources_sha256": profile_sources(profile),
            }
        },
        "measures": {
            key: {
                "measure_sha256": item.measure_sha256,
                "sources_sha256": measure_sources(item),
                "material_environment": dict(item.material_environment),
            }
            for key, item in measures.items()
        },
    }
    (tmp_path / "source-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "PROBE", probe)


def verify(profile, *, current_environment=True):
    measures = {item.id: item for item in profile.prepared_measures.values()}
    return verify_sources(
        PROBE, {profile.profile.id: profile}, measures, current_environment=current_environment
    )


def test_python_change_preserves_reference_sources_but_changes_research_identity(monkeypatch):
    original = prepare_game_research_profile(PROFILE)
    original_verification = verify(original)
    module = importlib.import_module("agentdeck.research.measure")
    actual = module.sys.version_info
    version = namedtuple("Version", "major minor micro releaselevel serial")
    monkeypatch.setattr(
        module.sys,
        "version_info",
        version(actual.major, actual.minor, actual.micro + 1, actual.releaselevel, actual.serial),
    )
    updated = prepare_game_research_profile(PROFILE)
    updated_verification = verify(updated)

    assert original.profile_sha256 != updated.profile_sha256
    assert original_verification["source_lock_sha256"] == updated_verification["source_lock_sha256"]
    before = original_verification["measures"]["combat-behavior"]
    after = updated_verification["measures"]["combat-behavior"]
    assert before["measure_sha256"] != after["measure_sha256"]
    assert before["material_environment_sha256"] != after["material_environment_sha256"]
    assert before["material_environment"]["python"] != after["material_environment"]["python"]


@pytest.mark.parametrize("change", ["implementation", "parameters", "agentdeck", "distribution"])
def test_reference_lock_rejects_material_changes_other_than_python(change):
    profile = prepare_game_research_profile(PROFILE)
    operation, measure = next(iter(profile.prepared_measures.items()))
    if change == "implementation":
        measure = replace(measure, implementation_sha256="f" * 64)
    elif change == "parameters":
        measure = replace(
            measure, declaration=replace(measure.declaration, parameters={"new": True})
        )
    else:
        environment = dict(measure.material_environment)
        environment["agentdeck" if change == "agentdeck" else "distribution:example"] = "999.0"
        measure = replace(measure, material_environment=environment)
    updated = replace(profile, prepared_measures={operation: measure})

    with pytest.raises(ValueError, match="sources changed"):
        verify(updated)


def test_reference_lock_rejects_profile_source_changes():
    profile = prepare_game_research_profile(PROFILE)
    with pytest.raises(ValueError, match="profiles sources changed"):
        verify(replace(profile, source_sha256="f" * 64))


def test_current_environment_does_not_replace_profile_measure_sources():
    profile = prepare_game_research_profile(PROFILE)
    operation, measure = next(iter(profile.prepared_measures.items()))
    changed = replace(
        profile, prepared_measures={operation: replace(measure, implementation_sha256="f" * 64)}
    )
    with pytest.raises(ValueError, match="profiles sources changed"):
        verify_sources(
            PROBE, {profile.profile.id: changed}, {measure.id: measure}, current_environment=True
        )


def test_reference_lock_rejects_different_probe(tmp_path):
    probe = tmp_path / "changed-probe.yaml"
    probe.write_bytes(PROBE.read_bytes() + b"\n# changed\n")
    (tmp_path / "source-lock.json").write_bytes((PROBE.parent / "source-lock.json").read_bytes())
    with pytest.raises(ValueError, match="different frozen probe"):
        verify_sources(probe, {}, {})


def test_engine_change_requires_explicit_comparison_and_preserves_actual_identities():
    profile = prepare_game_research_profile(PROFILE)
    lock = json.loads((PROBE.parent / "source-lock.json").read_text(encoding="utf-8"))
    operation, measure = next(iter(profile.prepared_measures.items()))
    baseline_measure = replace(
        measure, material_environment={**dict(measure.material_environment), "agentdeck": "0.0.0"}
    )
    baseline_profile = replace(profile, prepared_measures={operation: baseline_measure})
    lock["measures"][measure.id]["material_environment"] = dict(
        baseline_measure.material_environment
    )
    lock["measures"][measure.id]["sources_sha256"] = measure_sources(baseline_measure)
    lock["profiles"][profile.profile.id]["sources_sha256"] = profile_sources(baseline_profile)
    (PROBE.parent / "source-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(ValueError, match="sources changed"):
        verify(profile, current_environment=False)
    verification = verify(profile)
    assert verification["verification_mode"] == "current_environment"
    actual = verification["measures"]["combat-behavior"]
    assert actual["material_environment"]["agentdeck"] == __version__
    assert actual["measure_sha256"] == next(iter(profile.prepared_measures.values())).measure_sha256


def test_study_comparison_rejects_source_configuration_drift_and_never_mutates_plan():
    study = prepare_study(STUDY / "study.yaml")
    original = study.as_dict()
    verify_study_sources(study, study.plan_sha256, PROBE, current_environment=True)
    assert study.as_dict() == original
    group = study.execution_groups[0]
    assembly = group.prepared_assembly.as_dict()["assembly"]
    assembly["runs"][0]["matches"] += 1
    changed = replace(group, prepared_assembly=replace(group.prepared_assembly, assembly=assembly))
    changed_study = replace(study, execution_groups=(changed, *study.execution_groups[1:]))
    with pytest.raises(ValueError, match="Study plan changed"):
        verify_study_sources(changed_study, study.plan_sha256, PROBE, current_environment=True)


def test_current_environment_never_ignores_changed_game_source():
    study = prepare_study(STUDY / "study.yaml")
    group = study.execution_groups[0]
    assembly = group.prepared_assembly.as_dict()["assembly"]
    assembly["runs"][0]["game"]["version"]["implementation_sha256"] = "f" * 64
    changed = replace(group, prepared_assembly=replace(group.prepared_assembly, assembly=assembly))
    changed_study = replace(study, execution_groups=(changed, *study.execution_groups[1:]))
    with pytest.raises(ValueError, match="Study plan changed"):
        verify_study_sources(changed_study, study.plan_sha256, PROBE, current_environment=True)
