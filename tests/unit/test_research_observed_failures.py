"""Missing slots, observed failures, and authored Measure eligibility stay distinct."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from agentdeck import (
    build_record_corpus,
    derive_evidence,
    load_evidence,
    load_measure,
    prepare_measure,
)
from agentdeck.research._canonical import sha256_file, sha256_json
from agentdeck.research.measure import evaluate_measure
from test_research_audit import _import_manifest
from test_research_derivation import _execute_study, _write_research_files

FAILURE_RATE = """
def failure_rate(measure_input):
    records = measure_input.records
    failed = sum(
        record.payload["metadata"]["match"].get("outcome")
        in {"aborted", "unavailable", "execution_error"}
        for record in records
    )
    return [{
        "metric": "failure-rate", "dimensions": {}, "status": "available",
        "value": failed / len(records), "unit": "proportion",
        "support": {"count": len(records), "unit": "records"},
        "sources": [
            {"record_sha256": record.record_sha256, "pointer": "/metadata/match"}
            for record in records
        ],
    }]
"""


def _write_failure_measure(root):
    with (root / "measures.py").open("a") as stream:
        stream.write(FAILURE_RATE)
    measures = yaml.safe_load((root / "measures.yaml").read_text())
    measures["measures"].append(
        {
            "id": "failure-rate",
            "implementation": {"entrypoint": "measures.py:failure_rate", "artifacts": []},
            "analysis_eligibility": "observed_records",
        }
    )
    (root / "measures.yaml").write_text(yaml.safe_dump(measures))


def _failed_import(tmp_path, outcome="aborted", *, missing=False):
    root, study, execution = _execute_study(tmp_path)
    manifest = _import_manifest(tmp_path, execution)
    imported = yaml.safe_load(manifest.read_text())
    # Analyze one two-slot Cell, with a completed and an explicitly failed observation.
    entry = next(item for item in imported["records"] if item["cell_id"] == "partial")
    record_path = manifest.parent / entry["path"]
    payload = json.loads(record_path.read_text())
    payload["metadata"]["match"]["outcome"] = outcome
    payload["final_state"].pop("action")  # Performance is unavailable, not a zero score.
    record_path.write_text(json.dumps(payload))
    entry["record_sha256"] = sha256_file(record_path)
    if missing:
        imported["records"].remove(
            next(
                item
                for item in imported["records"]
                if item["cell_id"] == "partial" and item is not entry
            )
        )
    manifest.write_text(yaml.safe_dump(imported))
    _write_failure_measure(root)
    corpus = build_record_corpus(study, cell_ids=["partial"], imported_manifest=manifest)
    return root, study, corpus, manifest


@pytest.mark.parametrize("outcome", ["aborted", "unavailable", "execution_error"])
def test_complete_observations_support_failure_rate_without_available_performance(
    tmp_path, outcome
):
    root, study, corpus, manifest = _failed_import(tmp_path, outcome)
    original = {path: path.read_bytes() for path in manifest.parent.iterdir()}
    operational = prepare_measure(load_measure(root, "failure-rate"))
    performance = prepare_measure(load_measure(root, "observe-rate"))

    operational_evidence = derive_evidence(study, operational, corpus)
    performance_evidence = derive_evidence(study, performance, corpus)

    assert corpus.schema_version == 2 and corpus.complete
    assert operational_evidence.derivation_status == "complete"
    assert operational_evidence.results[0].value == 0.5
    assert operational_evidence.results[0].support_count == 2
    assert {source.record_sha256 for source in operational_evidence.results[0].sources} == {
        record.record_sha256 for record in corpus.records
    }
    assert operational_evidence.corpus_sha256 == performance_evidence.corpus_sha256
    assert operational_evidence.measure_analysis_eligibility == "observed_records"
    assert {item.code for item in operational_evidence.diagnostics} == {"corpus.observed-failure"}
    assert performance_evidence.corpus_complete
    assert performance_evidence.derivation_status == "unavailable"
    assert not performance_evidence.results
    assert "measure.ineligible-observations" in {
        item.code for item in performance_evidence.diagnostics
    }
    with pytest.raises(ValueError, match="ineligible"):
        evaluate_measure(performance, corpus)
    assert evaluate_measure(operational, corpus).results == operational_evidence.results
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(operational_evidence.as_dict()))
    assert load_evidence(path).as_dict() == operational_evidence.as_dict()
    assert {path: path.read_bytes() for path in original} == original


def test_missing_slot_blocks_every_eligibility_without_invoking_measure(tmp_path, monkeypatch):
    root, study, corpus, _ = _failed_import(tmp_path, missing=True)
    assert not corpus.complete
    assert "corpus.record-count-mismatch" in {item.code for item in corpus.diagnostics}

    def forbidden(*args):
        raise AssertionError("Missing observations must never reach Measure code")

    monkeypatch.setattr("agentdeck.research.evidence.evaluate_measure", forbidden)
    for measure_id in ("failure-rate", "observe-rate"):
        measure = prepare_measure(load_measure(root, measure_id))
        evidence = derive_evidence(study, measure, corpus)
        assert evidence.derivation_status == "unavailable"
        assert not evidence.results
        with pytest.raises(ValueError, match="ineligible"):
            evaluate_measure(measure, corpus)


def test_eligibility_changes_only_measure_identity_and_default_keeps_old_shape(tmp_path):
    root, study, corpus, _ = _failed_import(tmp_path)
    declaration = load_measure(root, "observe-rate")
    default = prepare_measure(declaration)
    explicit_default = prepare_measure(
        replace(declaration, analysis_eligibility="completed_records")
    )
    observed = prepare_measure(replace(declaration, analysis_eligibility="observed_records"))
    assert "analysis_eligibility" not in default.declaration.as_dict()
    assert default.as_dict() == explicit_default.as_dict()
    assert observed.measure_sha256 != default.measure_sha256
    assert observed.declaration.as_dict()["analysis_eligibility"] == "observed_records"
    assert study.plan_sha256 == corpus.plan_sha256
    assert corpus.corpus_sha256 == sha256_json(corpus.identity_payload())


@pytest.mark.parametrize("value", [None, False, [], "successful", "all"])
def test_unknown_analysis_eligibility_fails_declaration_validation(tmp_path, value):
    root, _, _ = _execute_study(tmp_path)
    payload = yaml.safe_load((root / "measures.yaml").read_text())
    payload["measures"][0]["analysis_eligibility"] = value
    (root / "measures.yaml").write_text(yaml.safe_dump(payload))
    with pytest.raises(ValueError, match="analysis_eligibility"):
        load_measure(root, "observe-rate")


def test_historical_schema_one_evidence_retains_original_identity_and_serialization():
    fixture = Path(__file__).parents[1] / "fixtures" / "research" / "evidence-v1.json"
    original = fixture.read_bytes()
    artifact = load_evidence(fixture)
    assert artifact.schema_version == 1
    assert (
        artifact.evidence_sha256
        == "f713bc1711954802b59783f03b4340bd7808c3d3b3532e263103d3418a131056"
    )
    assert artifact.as_dict() == json.loads(original)
    assert "analysis_eligibility" not in artifact.as_dict()["measure"]
    assert fixture.read_bytes() == original


def test_loader_rejects_rehashed_eligibility_contradiction(tmp_path):
    root, study, corpus, _ = _failed_import(tmp_path)
    evidence = derive_evidence(study, prepare_measure(load_measure(root, "failure-rate")), corpus)
    payload = evidence.as_dict()
    payload["measure"]["analysis_eligibility"] = "completed_records"
    payload["evidence_sha256"] = sha256_json(
        {key: value for key, value in payload.items() if key != "evidence_sha256"}
    )
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="ineligible"):
        load_evidence(path)


def test_continued_actual_failure_observations_reach_declared_operational_evidence(
    tmp_path, monkeypatch
):
    from agentdeck.research.continuation import continue_prepared_study
    from test_study_continuation import interrupted

    manifest, study, original = interrupted(tmp_path, monkeypatch, recorded=True)
    root = manifest.parent
    _write_research_files(root)
    _write_failure_measure(root)
    original_files = {
        path: path.read_bytes()
        for path in [original.receipt_path, *(record.path for record in original.records)]
    }
    continued = continue_prepared_study(manifest, study, [original], output_root=tmp_path / "runs")
    corpus = build_record_corpus(
        study, cell_ids=["partial", "full"], study_executions=[continued, original]
    )
    canonical = build_record_corpus(
        study, cell_ids=["partial", "full"], study_executions=[original, continued]
    )
    operational = derive_evidence(
        study, prepare_measure(load_measure(root, "failure-rate")), corpus
    )
    performance = derive_evidence(
        study, prepare_measure(load_measure(root, "observe-rate")), corpus
    )

    assert corpus.complete and canonical.corpus_sha256 == corpus.corpus_sha256
    assert operational.derivation_status == "complete"
    assert operational.results[0].value == 0.5
    assert operational.results[0].support_count == 2
    assert {diagnostic.code for diagnostic in operational.diagnostics} == {
        "corpus.observed-failure",
        "corpus.incomplete-execution",
    }
    assert performance.derivation_status == "unavailable" and not performance.results
    assert {record.source_identity for record in corpus.records} == {
        original.execution_sha256,
        continued.execution_sha256,
    }
    assert {path: path.read_bytes() for path in original_files} == original_files


def test_group_closure_error_is_preserved_without_blocking_completed_observations(tmp_path):
    root, study, execution = _execute_study(tmp_path)
    interrupted = replace(
        execution,
        complete=False,
        groups=(
            replace(execution.groups[0], complete=False, error="terminal receipt write failed"),
        ),
    )
    interrupted = replace(interrupted, execution_sha256=sha256_json(interrupted.identity_payload()))
    corpus = build_record_corpus(
        study, cell_ids=["partial", "full"], study_executions=[interrupted]
    )
    evidence = derive_evidence(study, prepare_measure(load_measure(root, "observe-rate")), corpus)
    assert corpus.complete
    assert {item.code for item in corpus.diagnostics} == {"corpus.incomplete-execution-group"}
    assert evidence.derivation_status == "complete"
    assert {result.value for result in evidence.results} == {1.0}
    assert evidence.diagnostics == corpus.diagnostics
    assert {record.source_identity for record in corpus.records} == {interrupted.execution_sha256}
