"""Regression proofs for Research identity, lineage, and failure boundaries."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agentdeck import (
    EvidenceCitation,
    FindingAuthor,
    FindingDeclaration,
    StudyExecutionError,
    build_record_corpus,
    derive_evidence,
    execute_prepared_study,
    load_evidence,
    load_study_execution,
    prepare_finding,
    prepare_measure,
    load_measure,
    prepare_study,
    select_study,
)
from agentdeck.research._canonical import sha256_json
from agentdeck.research.measure import _resolve_json_pointer
from test_research_derivation import _execute_study, _write_research_files
from test_study import write_study


@pytest.fixture
def research_case(tmp_path):
    root, study, execution = _execute_study(tmp_path)
    corpus = build_record_corpus(study, cell_ids=["partial", "full"], study_executions=[execution])
    measure = prepare_measure(load_measure(root, "record-count"))
    evidence = derive_evidence(study, measure, corpus)
    return root, study, execution, corpus, measure, evidence


@pytest.mark.parametrize(
    "pointer", ["/items/-1", "/items/00", "/items/+0", "/items/ 0", "/bad~2key"]
)
def test_me9_json_pointer_rejects_non_rfc6901_paths(pointer):
    with pytest.raises(ValueError):
        _resolve_json_pointer({"items": ["zero", "last"], "bad~2key": "invalid escape"}, pointer)


def test_ev12_root_source_locator_survives_evidence_roundtrip(research_case, tmp_path):
    _, study, _, corpus, measure, _ = research_case
    from agentdeck.research.measure import _prepare_result

    result = _prepare_result(
        {
            "metric": "whole-record",
            "dimensions": {},
            "status": "available",
            "value": 1,
            "sources": [{"record_sha256": corpus.records[0].record_sha256, "pointer": ""}],
        },
        corpus,
    )
    evidence = replace(
        derive_evidence(study, measure, corpus), results=(result,), evidence_sha256=""
    )
    evidence = replace(evidence, evidence_sha256=sha256_json(evidence.identity_payload()))
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(evidence.as_dict()))
    assert load_evidence(path).as_dict() == evidence.as_dict()


@pytest.mark.parametrize(
    "mutation",
    [
        "nested_value",
        "empty_value",
        "missing_diagnostic",
        "duplicate",
        "unknown_status",
        "false_complete",
        "extra_field",
    ],
)
def test_ev10_ev11_loader_rejects_invalid_rehashed_evidence(research_case, tmp_path, mutation):
    *_, evidence = research_case
    payload = evidence.as_dict()
    if mutation == "nested_value":
        payload["results"][0]["value"] = {"claim": "nested report"}
    elif mutation == "empty_value":
        payload["results"][0]["value"] = []
    elif mutation == "missing_diagnostic":
        payload["results"][0]["status"] = "unavailable"
        payload["results"][0].pop("value")
    elif mutation == "duplicate":
        payload["results"].append(dict(payload["results"][0]))
    elif mutation == "unknown_status":
        payload["derivation_status"] = "verified"
    elif mutation == "false_complete":
        payload["corpus"]["complete"] = False
    else:
        payload["study"]["scientifically_valid"] = True
    for result in payload["results"]:
        result["result_sha256"] = sha256_json(
            {k: v for k, v in result.items() if k != "result_sha256"}
        )
    payload["evidence_sha256"] = sha256_json(
        {k: v for k, v in payload.items() if k != "evidence_sha256"}
    )
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        load_evidence(path)


@pytest.mark.parametrize(
    "field,value",
    [("phase_id", "foreign"), ("assembly_run", "foreign"), ("execution_group_id", "foreign")],
)
def test_ev3_current_corpus_rejects_misbound_receipt(research_case, field, value):
    _, study, execution, *_ = research_case
    group = execution.groups[0]
    run = group.runs[0]
    record = replace(run.records[0], **{field: value})
    changed = replace(
        execution,
        groups=(
            replace(
                group, runs=(replace(run, records=(record, *run.records[1:])), *group.runs[1:])
            ),
        ),
    )
    changed = replace(changed, execution_sha256=sha256_json(changed.identity_payload()))
    with pytest.raises(ValueError):
        build_record_corpus(study, cell_ids=["partial", "full"], study_executions=[changed])


def test_ev7_stale_execution_identity_rejected(research_case):
    _, study, execution, *_ = research_case
    changed = replace(execution, execution_id="changed-without-rehash")
    with pytest.raises(ValueError):
        build_record_corpus(study, cell_ids=["partial", "full"], study_executions=[changed])


def test_ev22_incomplete_selected_run_is_distinct_from_complete_observations(research_case):
    _, study, execution, _, measure, _ = research_case
    group = execution.groups[0]
    changed = replace(
        execution,
        complete=False,
        groups=(
            replace(
                group,
                complete=False,
                error="unknown outcome",
                runs=(
                    *group.runs[:-1],
                    replace(group.runs[-1], complete=False, error="unknown outcome"),
                ),
            ),
        ),
    )
    changed = replace(changed, execution_sha256=sha256_json(changed.identity_payload()))
    corpus = build_record_corpus(study, cell_ids=["partial", "full"], study_executions=[changed])
    assert corpus.complete
    assert "corpus.incomplete-execution" in {item.code for item in corpus.diagnostics}
    assert derive_evidence(study, measure, corpus).derivation_status == "unavailable"
    unaffected = build_record_corpus(study, cell_ids=["partial"], study_executions=[changed])
    assert unaffected.complete
    assert {item.code for item in unaffected.diagnostics} == {"corpus.incomplete-execution-group"}
    unaffected_evidence = derive_evidence(study, measure, unaffected)
    assert unaffected_evidence.derivation_status == "complete"
    assert unaffected_evidence.diagnostics == unaffected.diagnostics
    operational = prepare_measure(
        replace(measure.declaration, analysis_eligibility="observed_records")
    )
    accepted = derive_evidence(study, operational, corpus)
    assert accepted.derivation_status == "complete"
    assert accepted.diagnostics == corpus.diagnostics


def test_ev7_unavailable_derivation_still_rejects_stale_corpus_identity(research_case):
    _, study, _, corpus, measure, _ = research_case
    changed = replace(corpus, complete=False)
    with pytest.raises(ValueError):
        derive_evidence(study, measure, changed)


def test_fi1_fi3_fi4_python_declaration_cannot_bypass_contract():
    declaration = FindingDeclaration("invalid", "A claim", FindingAuthor("", "unknown"), (), ())
    with pytest.raises(ValueError):
        prepare_finding(declaration, [])


def test_fi2_finding_rejects_changed_evidence_under_old_hash(research_case):
    *_, evidence = research_case
    declaration = FindingDeclaration(
        "finding",
        "Claim",
        FindingAuthor("A", "human"),
        (
            EvidenceCitation(
                "supports", evidence.evidence_sha256, evidence.results[0].result_sha256
            ),
        ),
        ("Limited scope.",),
    )
    with pytest.raises(ValueError):
        prepare_finding(declaration, [replace(evidence, study_intent="changed")])


def test_sp5_group_receipt_write_failure_preserves_records_once(tmp_path, monkeypatch):
    import agentdeck.research.execution as module

    manifest = write_study(tmp_path / "study")
    study = prepare_study(manifest)
    original = module.write_json_once
    failed = False

    def fail_once(path, value):
        nonlocal failed
        if path.name == "execution.json" and path.parent.name == "main" and not failed:
            failed = True
            raise OSError("injected receipt write failure")
        original(path, value)

    monkeypatch.setattr(module, "write_json_once", fail_once)
    with pytest.raises(StudyExecutionError) as caught:
        execute_prepared_study(
            manifest, study, select_study(study, all_groups=True), output_root=tmp_path / "runs"
        )
    execution = caught.value.execution
    assert not execution.complete
    assert len(execution.groups) == 1
    assert len(execution.records) == 4
    assert load_study_execution(execution.receipt_path).as_dict() == execution.as_dict()


@pytest.mark.parametrize("change", ["root_usage", "run_count", "group_complete", "selection_hash"])
def test_sp6_receipt_loader_rejects_self_inconsistent_rehashed_content(
    research_case, tmp_path, change
):
    _, _, execution, *_ = research_case
    payload = execution.as_dict()
    if change == "root_usage":
        payload["usage"]["calls"] += 1
    elif change == "run_count":
        payload["groups"][0]["runs"][0]["expected_matches"] += 1
    elif change == "group_complete":
        payload["groups"][0]["runs"][0]["complete"] = False
    else:
        payload["selection_sha256"] = "0" * 64
    payload["execution_sha256"] = sha256_json(
        {k: v for k, v in payload.items() if k != "execution_sha256"}
    )
    path = execution.execution_root / f"invalid-{change}.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        load_study_execution(path)


@pytest.mark.parametrize("schema", [True, 1.0])
def test_research_loaders_reject_noninteger_schema(tmp_path, schema):
    import yaml

    root = write_study(tmp_path / "study").parent
    _write_research_files(root)
    for name, loader in [("measures.yaml", lambda p: load_measure(p, "record-count"))]:
        path = root / name
        data = yaml.safe_load(path.read_text())
        data["schema_version"] = schema
        path.write_text(yaml.safe_dump(data))
        with pytest.raises(ValueError):
            loader(path)


def test_me2_evaluate_rejects_forged_corpus_hash(research_case):
    from agentdeck import evaluate_measure

    _, _, _, corpus, measure, _ = research_case
    with pytest.raises(ValueError):
        evaluate_measure(measure, replace(corpus, corpus_sha256="0" * 64))


def test_me7_canonical_json_rejects_colliding_mapping_keys():
    from agentdeck.research._canonical import canonical_json_bytes

    with pytest.raises(ValueError):
        canonical_json_bytes({1: "first", "1": "second"})


def test_me5_custom_measure_normalized_relative_path_prepares(tmp_path):
    import yaml

    source = tmp_path / "measures.yaml"
    (tmp_path / "metric.py").write_text("def measure(inputs):\n    return []\n")
    source.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "measures": [
                    {
                        "id": "custom",
                        "implementation": {"entrypoint": "./metric.py:measure"},
                        "parameters": {},
                    }
                ],
            }
        )
    )
    assert prepare_measure(load_measure(source, "custom")).measure_sha256


def test_as4_prepared_assembly_rejects_tampered_descriptor(tmp_path):
    from agentdeck import PreparedAssembly, prepare_assembly
    from test_assembly import write_assembly

    prepared = prepare_assembly(write_assembly(tmp_path))
    changed = prepared.as_dict()
    changed["assembly"]["runs"][0]["matches"] = 999
    with pytest.raises(ValueError):
        PreparedAssembly.from_dict(changed)


def test_as14_assembly_receipt_is_deeply_immutable(tmp_path):
    from agentdeck import execute_prepared_assembly, prepare_assembly
    from test_assembly import write_assembly

    entrypoint = write_assembly(tmp_path)
    execution = execute_prepared_assembly(
        entrypoint, prepare_assembly(entrypoint), output_root=tmp_path / "runs"
    )
    before = execution.as_dict()
    with pytest.raises(TypeError):
        execution.runs[0].custody["known_unincorporated_usage"]["calls"] = 99
    assert execution.as_dict() == before


@pytest.mark.parametrize("value", [True, 1.5])
def test_as6_match_count_rejects_non_integer_or_boolean(value):
    from agentdeck import AssemblyRun, FixedDamageGame, PlayerFactory, MockPlayer

    with pytest.raises(ValueError):
        AssemblyRun(
            "run", FixedDamageGame(), [PlayerFactory(MockPlayer, {"name": "p"})], matches=value
        )


def test_as6_callable_configuration_is_not_silently_omitted(tmp_path):
    from agentdeck import prepare_assembly
    from test_assembly import ASSEMBLY_SOURCE, write_assembly

    source = ASSEMBLY_SOURCE.replace(
        '"actions": ["ATTACK"],', '"actions": ["ATTACK"], "callback": lambda: 1,'
    )
    with pytest.raises(ValueError, match="callback"):
        prepare_assembly(write_assembly(tmp_path, source))


def test_as11_prepare_ignores_stale_entrypoint_bytecode(tmp_path):
    import os
    import py_compile
    from agentdeck import prepare_assembly
    from test_assembly import ASSEMBLY_SOURCE, write_assembly

    entrypoint = write_assembly(tmp_path)
    timestamp = entrypoint.stat().st_mtime
    py_compile.compile(str(entrypoint), doraise=True)
    entrypoint.write_text(ASSEMBLY_SOURCE.replace("max_health=40", "max_health=60"))
    os.utime(entrypoint, (timestamp, timestamp))
    prepared = prepare_assembly(entrypoint)
    assert prepared.assembly["runs"][0]["game"]["configuration"]["config"]["max_health"] == 60


def test_me7_lazy_local_import_uses_declared_package_without_writing_cache(research_case):
    from agentdeck import evaluate_measure

    root, _, _, corpus, _, _ = research_case
    (root / "helper.py").write_text("VALUE = 7\n")
    (root / "lazy.py").write_text(
        "def measure(inputs):\n    import helper\n    return [{'metric': 'value', 'dimensions': {}, 'status': 'available', 'value': helper.VALUE}]\n"
    )
    import yaml

    (root / "lazy.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "measures": [
                    {
                        "id": "lazy",
                        "implementation": {
                            "entrypoint": "lazy.py:measure",
                            "artifacts": ["helper.py"],
                        },
                        "parameters": {},
                    }
                ],
            }
        )
    )
    prepared = prepare_measure(load_measure(root / "lazy.yaml", "lazy"))
    result = evaluate_measure(prepared, corpus)
    assert result.results[0].value == 7
    assert not list(root.rglob("__pycache__"))


def test_as11_fresh_declared_helper_source_beats_stale_bytecode(tmp_path):
    import os
    import py_compile
    from agentdeck import prepare_assembly
    from test_assembly import ASSEMBLY_SOURCE, write_assembly

    helper = tmp_path / "helper.py"
    helper.write_text("HEALTH = 40\n")
    timestamp = helper.stat().st_mtime
    py_compile.compile(str(helper), doraise=True)
    helper.write_text("HEALTH = 60\n")
    os.utime(helper, (timestamp, timestamp))
    source = "from helper import HEALTH\n" + ASSEMBLY_SOURCE.replace(
        "max_health=40", "max_health=HEALTH"
    )
    prepared = prepare_assembly(write_assembly(tmp_path, source), artifacts=["helper.py"])
    assert prepared.assembly["runs"][0]["game"]["configuration"]["config"]["max_health"] == 60


def test_source_loading_restores_foreign_module_path_and_bytecode_on_failure(tmp_path):
    import sys
    from types import ModuleType
    from agentdeck.core._source_loading import authored_source

    root = tmp_path / "source"
    root.mkdir()
    (root / "helper.py").write_text("VALUE = 7\n")
    foreign = ModuleType("helper")
    foreign.VALUE = 99
    previous = sys.modules.get("helper")
    sys.modules["helper"] = foreign
    previous_path = list(sys.path)
    previous_meta = list(sys.meta_path)
    previous_bytecode = sys.dont_write_bytecode
    try:
        with pytest.raises(RuntimeError):
            with authored_source(root):
                import helper

                assert helper.VALUE == 7
                raise RuntimeError("injected")
        assert sys.modules["helper"] is foreign
        assert sys.path == previous_path
        assert sys.meta_path == previous_meta
        assert sys.dont_write_bytecode == previous_bytecode
        assert not list(root.rglob("__pycache__"))
    finally:
        if previous is None:
            sys.modules.pop("helper", None)
        else:
            sys.modules["helper"] = previous


def test_source_loading_isolates_concurrent_packages_with_same_helper_name(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from agentdeck.core._source_loading import authored_source

    roots = []
    for index in range(4):
        root = tmp_path / str(index)
        root.mkdir()
        (root / "helper.py").write_text(f"VALUE = {index}\n")
        roots.append(root)

    def read(root):
        with authored_source(root):
            import helper

            return helper.VALUE

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(read, roots * 3)) == list(range(4)) * 3
    assert not list(tmp_path.rglob("__pycache__"))


def test_as7_lazy_game_import_works_during_execution_without_source_mutation(tmp_path):
    from agentdeck import execute_prepared_assembly, prepare_assembly
    from test_study import ASSEMBLY_SOURCE

    root = tmp_path / "source"
    root.mkdir()
    (root / "helper.py").write_text('ACTION = "OBSERVE"\n')
    source = ASSEMBLY_SOURCE.replace(
        "def update(self, game_state, player, action, *, rng):",
        'def update(self, game_state, player, action, *, rng):\n        import helper\n        assert helper.ACTION == "OBSERVE"',
    )
    entrypoint = root / "assembly.py"
    entrypoint.write_text(source)
    prepared = prepare_assembly(entrypoint, artifacts=["helper.py"])
    execution = execute_prepared_assembly(entrypoint, prepared, output_root=tmp_path / "runs")
    assert execution.complete
    assert not list(root.rglob("__pycache__"))


@pytest.mark.parametrize("selectors", [[], ["--all", "--phase", "p1"]])
def test_sc3_sc8_selector_failure_emits_json_and_exit_three(tmp_path, selectors):
    from test_study_cli import run_cli

    manifest = write_study(tmp_path / "study")
    result = run_cli(
        "study",
        "run",
        str(manifest),
        *selectors,
        "--approve",
        "0" * 64,
        "--output-root",
        str(tmp_path / "runs"),
        "--json",
    )
    assert result.returncode == 3
    assert json.loads(result.stdout)["ok"] is False
    assert not (tmp_path / "runs").exists()


def test_sc5_output_inside_source_is_structured_failure_before_calls(tmp_path):
    from test_study_cli import run_cli

    manifest = write_study(tmp_path / "study")
    plan = prepare_study(manifest)
    result = run_cli(
        "study",
        "run",
        str(manifest),
        "--all",
        "--approve",
        plan.plan_sha256,
        "--output-root",
        str(manifest.parent / "runs"),
        "--json",
    )
    assert result.returncode == 4
    assert json.loads(result.stdout)["ok"] is False
    assert "Traceback" not in result.stderr
    assert not (manifest.parent / "runs").exists()


def test_st11_preflight_can_contextualize_but_cannot_support_finding(research_case):
    *_, evidence = research_case
    preflight = replace(
        evidence, phases=({"id": "preflight", "kind": "preflight"},), evidence_sha256=""
    )
    preflight = replace(preflight, evidence_sha256=sha256_json(preflight.identity_payload()))
    citation = EvidenceCitation(
        "supports", preflight.evidence_sha256, preflight.results[0].result_sha256
    )
    declaration = FindingDeclaration(
        "finding", "Claim", FindingAuthor("A", "human"), (citation,), ("Limited.",)
    )
    with pytest.raises(ValueError, match="preflight"):
        prepare_finding(declaration, [preflight])
    declaration = replace(
        declaration,
        citations=(
            EvidenceCitation(
                "supports", evidence.evidence_sha256, evidence.results[0].result_sha256
            ),
            replace(citation, relation="contextualizes"),
        ),
    )
    assert prepare_finding(declaration, [evidence, preflight]).finding_sha256


def test_gvp3_unresolved_closure_order_has_stable_description():
    from agentdeck.core.game_version import describe_game_version

    class First:
        GAME_FAMILY_ID = "fixture"
        GAME_IMPLEMENTATION_MODULES = ("agentdeck.core.game_version", "agentdeck.missing")

    class Second(First):
        GAME_IMPLEMENTATION_MODULES = tuple(reversed(First.GAME_IMPLEMENTATION_MODULES))

    assert describe_game_version(First()) == describe_game_version(Second())


def test_gvp6_broken_package_import_does_not_block_game_provenance(monkeypatch):
    from agentdeck.core.game_version import describe_game_version

    class Declared:
        GAME_IMPLEMENTATION_MODULES = ("broken.package",)

    def broken(*args):
        raise RuntimeError("package import failure")

    monkeypatch.setattr("agentdeck.core.game_version.importlib.util.find_spec", broken)
    assert describe_game_version(Declared())["assurance"] == "unresolved"


def _import_manifest(tmp_path, execution):
    import shutil
    import yaml

    root = tmp_path / "imported"
    root.mkdir()
    records = []
    for receipt in execution.records:
        shutil.copyfile(receipt.path, root / receipt.path.name)
        records.append({**receipt.as_dict(), "path": receipt.path.name})
    manifest = root / "corpus.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "source": {"id": "fixture", "revision": "a" * 40, "original_protocol": None},
                "records": records,
            }
        )
    )
    return manifest


def test_ev14_imported_corpus_is_portable_and_explicit(research_case, tmp_path):
    import shutil

    _, study, execution, _, measure, _ = research_case
    manifest = _import_manifest(tmp_path, execution)
    corpus = build_record_corpus(study, cell_ids=["partial", "full"], imported_manifest=manifest)
    assert corpus.complete and corpus.origin_kind == "imported"
    assert all(record.binding_authority == "authored_import_manifest" for record in corpus.records)
    shutil.copytree(manifest.parent, tmp_path / "relocated")
    other = build_record_corpus(
        study,
        cell_ids=["partial", "full"],
        imported_manifest=tmp_path / "relocated" / "corpus.yaml",
    )
    assert other.corpus_sha256 == corpus.corpus_sha256
    assert (
        derive_evidence(study, measure, other).evidence_sha256
        == derive_evidence(study, measure, corpus).evidence_sha256
    )


@pytest.mark.parametrize(
    "mutation", ["unknown_cell", "duplicate", "changed_seed", "missing_events", "mutable_revision"]
)
def test_ev2_ev3_imported_corpus_rejects_invalid_explicit_membership(
    research_case, tmp_path, mutation
):
    import hashlib
    import yaml

    _, study, execution, *_ = research_case
    manifest = _import_manifest(tmp_path, execution)
    payload = yaml.safe_load(manifest.read_text())
    if mutation == "unknown_cell":
        payload["records"][0]["cell_id"] = "foreign"
    elif mutation == "duplicate":
        payload["records"].append(dict(payload["records"][0]))
    elif mutation == "changed_seed":
        payload["records"][0]["effective_seed"] += 999
    elif mutation == "mutable_revision":
        payload["source"]["revision"] = "latest"
    else:
        item = payload["records"][0]
        path = manifest.parent / item["path"]
        record = json.loads(path.read_text())
        record.pop("events")
        path.write_text(json.dumps(record))
        item["record_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest.write_text(yaml.safe_dump(payload))
    with pytest.raises(ValueError):
        build_record_corpus(study, cell_ids=["partial", "full"], imported_manifest=manifest)


def test_ev4_partial_corpus_keeps_measure_uninvoked_and_records_unchanged(
    research_case, tmp_path, monkeypatch
):
    import yaml

    _, study, execution, _, measure, _ = research_case
    manifest = _import_manifest(tmp_path, execution)
    payload = yaml.safe_load(manifest.read_text())
    payload["records"].pop()
    manifest.write_text(yaml.safe_dump(payload))
    before = {path: path.read_bytes() for path in manifest.parent.iterdir()}
    corpus = build_record_corpus(study, cell_ids=["partial", "full"], imported_manifest=manifest)

    def forbidden(*args):
        raise AssertionError("Measure invoked for incomplete corpus")

    monkeypatch.setattr("agentdeck.research.evidence.evaluate_measure", forbidden)
    evidence = derive_evidence(study, measure, corpus)
    assert evidence.derivation_status == "unavailable"
    assert evidence.results == ()
    assert all(path.read_bytes() == content for path, content in before.items())


@pytest.mark.parametrize("field,value", [("match_index", 9), ("effective_seed", 9999)])
def test_as13_invalid_exact_slot_prevents_completion_and_next_run(
    tmp_path, monkeypatch, field, value
):
    import agentdeck.core.assembly as module
    from test_assembly import write_assembly

    entrypoint = write_assembly(tmp_path)
    prepared = module.prepare_assembly(entrypoint)
    original = module._assembly_record_receipts

    def corrupted(*args):
        records = original(*args)
        return (replace(records[0], **{field: value}), *records[1:])

    monkeypatch.setattr(module, "_assembly_record_receipts", corrupted)
    with pytest.raises(module.AssemblyExecutionError) as caught:
        module.execute_prepared_assembly(entrypoint, prepared, output_root=tmp_path / "runs")
    assert not caught.value.execution.complete
    assert len(caught.value.execution.runs) == 1
    assert len(caught.value.execution.records) == 1
    assert (tmp_path / "runs" / "assembly-execution.json").is_file()


@pytest.mark.parametrize("source", ["monitor", "player"])
def test_as14_construction_failures_leave_durable_empty_receipt(tmp_path, monkeypatch, source):
    import agentdeck.core.assembly as module
    from test_assembly import write_assembly

    entrypoint = write_assembly(tmp_path)
    prepared = module.prepare_assembly(entrypoint)

    def failed(*args):
        raise RuntimeError("construction failed")

    factory = failed if source == "monitor" else None
    if source == "player":
        monkeypatch.setattr(module.PlayerFactory, "create", failed)
    with pytest.raises(module.AssemblyExecutionError) as caught:
        module.execute_prepared_assembly(
            entrypoint, prepared, output_root=tmp_path / "runs", runtime_monitor_factory=factory
        )
    execution = caught.value.execution
    assert not execution.complete
    assert len(execution.runs) == 1
    assert execution.records == ()
    assert execution.calls == 0
    assert (
        json.loads((tmp_path / "runs" / "assembly-execution.json").read_text())
        == execution.as_dict()
    )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf"), {}, []])
def test_me8_invalid_available_result_never_seals_evidence(research_case, value):
    root, study, _, corpus, *_ = research_case
    import yaml

    (root / "invalid.py").write_text(
        'from math import nan, inf\ndef measure(inputs):\n    return [{"metric": "value", "status": "available", "value": '
        + repr(value)
        + "}]\n"
    )
    path = root / "invalid.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "measures": [
                    {
                        "id": "invalid",
                        "implementation": {"entrypoint": "invalid.py:measure"},
                        "parameters": {},
                    }
                ],
            }
        )
    )
    measure = prepare_measure(load_measure(path, "invalid"))
    with pytest.raises(ValueError):
        derive_evidence(study, measure, corpus)


def test_me5_declared_dependency_change_invalidates_measure_before_invocation(research_case):
    root, study, _, corpus, *_ = research_case
    measure = prepare_measure(load_measure(root, "observe-rate"))
    (root / "measures.py").write_text(
        'def observe_rate(inputs):\n    raise AssertionError("changed source must not be evaluated")\n'
    )
    with pytest.raises(ValueError, match="changed"):
        derive_evidence(study, measure, corpus)


def test_me7_corpus_snapshot_and_parameters_are_deeply_immutable(research_case):
    _, _, _, corpus, measure, _ = research_case
    with pytest.raises(TypeError):
        corpus.records[0].payload["metadata"]["context"]["match_index"] = 999
    with pytest.raises(TypeError):
        measure.declaration.parameters["injected"] = 99
    detached = corpus.as_dict()
    detached["records"][0]["match_id"] = "injected"
    assert corpus.as_dict()["records"][0]["match_id"] != "injected"


def test_gr4_gr5_invalid_profile_fails_before_loading_measure(tmp_path, monkeypatch):
    import yaml
    from agentdeck import load_game_research_profile

    root = write_study(tmp_path / "study").parent
    _write_research_files(root)
    path = root / "research-profile.yaml"
    data = yaml.safe_load(path.read_text())
    data["opportunities"][0]["boundaries"] = []
    path.write_text(yaml.safe_dump(data))

    def forbidden(*args):
        raise AssertionError("Measure loaded")

    monkeypatch.setattr("agentdeck.research.profile.prepare_measure", forbidden)
    with pytest.raises(ValueError, match="boundaries"):
        load_game_research_profile(path)


def test_gr7_profile_change_keeps_study_and_measure_identity(research_case):
    from agentdeck import prepare_game_research_profile

    root, study, *_ = research_case
    before = prepare_game_research_profile(root)
    text = (root / "research-profile.yaml").read_text()
    (root / "research-profile.yaml").write_text(
        text.replace("One decision", "One bounded decision")
    )
    after = prepare_game_research_profile(root)
    assert before.profile_sha256 != after.profile_sha256
    assert (
        before.prepared_measures["observe-rate"].measure_sha256
        == after.prepared_measures["observe-rate"].measure_sha256
    )
    assert prepare_study(root).plan_sha256 == study.plan_sha256


def test_st3_ev7_stale_study_cannot_relabel_existing_evidence(research_case):
    _, study, execution, corpus, measure, _ = research_case
    changed = replace(study, definition=replace(study.definition, intent="exploratory"))
    with pytest.raises(ValueError, match="identity"):
        derive_evidence(changed, measure, corpus)
    with pytest.raises(ValueError, match="identity"):
        build_record_corpus(changed, cell_ids=["partial"], study_executions=[execution])
    with pytest.raises(ValueError, match="identity"):
        select_study(changed, all_groups=True)


def test_ev8_corpus_order_is_cell_then_record_hash(research_case):
    _, study, execution, *_ = research_case
    corpus = build_record_corpus(study, cell_ids=["full", "partial"], study_executions=[execution])
    assert corpus.cell_ids == ("partial", "full")
    for cell_id in corpus.cell_ids:
        hashes = [record.record_sha256 for record in corpus.records if record.cell_id == cell_id]
        assert hashes == sorted(hashes)
    assert corpus.complete


def test_ev21_disjoint_receipts_compose_in_study_order(tmp_path):
    from test_study import study_payload

    payload = study_payload()
    payload["phases"] = [{"id": "p0", "kind": "preflight"}, {"id": "p1", "kind": "study"}]
    payload["execution_groups"] = [
        {"id": "preflight", "phase": "p0", "entrypoint": "assembly.py"},
        {"id": "main", "phase": "p1", "entrypoint": "assembly.py"},
    ]
    original_cells = payload["cells"]
    payload["cells"] = [
        {**cell, "id": f'{group}-{cell["id"]}', "execution_group": group}
        for group in ("preflight", "main")
        for cell in original_cells
    ]
    manifest = write_study(tmp_path / "study", payload=payload)
    study = prepare_study(manifest)
    executions = [
        execute_prepared_study(
            manifest,
            study,
            select_study(study, execution_group_ids=[group]),
            output_root=tmp_path / "runs",
        )
        for group in ("preflight", "main")
    ]
    ids = [cell["id"] for cell in payload["cells"]]
    first = build_record_corpus(study, cell_ids=ids, study_executions=executions)
    second = build_record_corpus(study, cell_ids=ids, study_executions=list(reversed(executions)))
    assert first.complete and first.corpus_sha256 == second.corpus_sha256
    assert {record.phase_kind for record in first.records} == {"preflight", "study"}
    with pytest.raises(ValueError, match="overlap|duplicate"):
        build_record_corpus(study, cell_ids=ids, study_executions=[executions[0], executions[0]])


def test_me8_explicit_available_null_is_distinct_from_missing_and_unavailable(
    research_case, tmp_path
):
    from agentdeck.research.measure import _prepare_result

    *_, evidence = research_case
    result = _prepare_result(
        {"metric": "explicit-null", "status": "available", "value": None}, None
    )
    assert result.as_dict()["value"] is None
    with pytest.raises(ValueError, match="requires value"):
        _prepare_result({"metric": "explicit-null", "status": "available"}, None)
    unavailable = _prepare_result(
        {
            "metric": "explicit-null",
            "status": "unavailable",
            "diagnostic": {"code": "input.missing", "message": "No observation"},
        },
        None,
    )
    assert "value" not in unavailable.as_dict()
    assert result.result_sha256 != unavailable.result_sha256
    artifact = replace(evidence, results=(result,), evidence_sha256="")
    artifact = replace(artifact, evidence_sha256=sha256_json(artifact.identity_payload()))
    path = tmp_path / "null-evidence.json"
    path.write_text(json.dumps(artifact.as_dict()))
    assert load_evidence(path).as_dict() == artifact.as_dict()


def test_sc9_partial_execution_has_nonzero_exit_and_durable_receipt(tmp_path):
    from test_study_cli import run_cli
    from test_study import ASSEMBLY_SOURCE

    source = ASSEMBLY_SOURCE.replace(
        "def player(name):",
        'class FailingPlayer(MockPlayer):\n    def __init__(self, **kwargs):\n        raise RuntimeError("fixture construction failure")\n\ndef player(name):',
    ).replace("        MockPlayer,", "        FailingPlayer,")
    manifest = write_study(tmp_path / "study", assembly=source)
    study = prepare_study(manifest)
    result = run_cli(
        "study",
        "run",
        str(manifest),
        "--all",
        "--approve",
        study.plan_sha256,
        "--output-root",
        str(tmp_path / "runs"),
        "--json",
    )
    assert result.returncode == 5
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["data"]["execution"]["complete"] is False
    from pathlib import Path

    receipt = Path(payload["data"]["output_root"]) / payload["data"]["receipt_path"]
    assert load_study_execution(receipt).complete is False


def test_re4_me3_builtin_repeated_derivation_needs_no_provider_network_clock_or_entropy(
    research_case, monkeypatch
):
    _, study, _, corpus, measure, evidence = research_case

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected external observation")

    monkeypatch.setattr("agentdeck.core.assembly.PlayerFactory.create", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    monkeypatch.setattr("time.time", forbidden)
    monkeypatch.setattr("random.random", forbidden)
    assert derive_evidence(study, measure, corpus).as_dict() == evidence.as_dict()


def test_me11_missing_material_distribution_does_not_fallback(research_case):
    _, _, _, _, measure, _ = research_case
    changed = replace(
        measure.declaration,
        material_distributions=("agentdeck-nonexistent-audit-distribution-00000000",),
    )
    with pytest.raises(ValueError, match="unavailable"):
        prepare_measure(changed)


def test_as14_valid_records_survive_an_invalid_emitted_record(tmp_path, monkeypatch):
    import agentdeck.core.assembly as module
    from test_assembly import ASSEMBLY_SOURCE, write_assembly

    entrypoint = write_assembly(tmp_path, ASSEMBLY_SOURCE.replace("matches=1,", "matches=2,"))
    prepared = module.prepare_assembly(entrypoint)
    original_play = module.AgentDeck.play

    def corrupt_second(deck, *args, **kwargs):
        results = original_play(deck, *args, **kwargs)
        paths = sorted(
            __import__("pathlib").Path(deck.session.record_directory).glob("match_*.json")
        )
        corrupt = json.loads(paths[-1].read_text())
        corrupt["metadata"]["context"]["match_index"] = "invalid"
        paths[-1].write_text(json.dumps(corrupt))
        return results

    monkeypatch.setattr(module.AgentDeck, "play", corrupt_second)
    with pytest.raises(module.AssemblyExecutionError) as caught:
        module.execute_prepared_assembly(entrypoint, prepared, output_root=tmp_path / "runs")
    execution = caught.value.execution
    assert len(execution.runs) == 1
    assert len(execution.records) == 1
    assert not execution.complete
    assert execution.records[0].is_file()
    assert (
        json.loads((tmp_path / "runs" / "assembly-execution.json").read_text())
        == execution.as_dict()
    )


def test_me5_mutating_authored_source_during_prepare_cannot_seal_old_identity(tmp_path):
    root = tmp_path / "package"
    root.mkdir()
    (root / "helper.py").write_text("VALUE = 1\n")
    (root / "measure.py").write_text(
        "from pathlib import Path\n"
        'path = Path(__file__).with_name("helper.py")\n'
        'path.write_text("VALUE = 2\\n")\n'
        "def count(value):\n"
        "    return []\n"
    )
    (root / "measures.yaml").write_text(
        "schema_version: 1\nmeasures:\n  - id: custom\n"
        "    implementation:\n      entrypoint: measure.py:count\n"
        "      artifacts: [helper.py]\n"
    )
    with pytest.raises(ValueError, match="changed during preparation"):
        prepare_measure(load_measure(root, "custom"))


def test_re1_gr1_execution_kernel_has_no_research_import_dependency():
    import ast
    from pathlib import Path
    import agentdeck

    root = Path(agentdeck.__file__).parent
    violations = []
    for package in ("core", "games", "players", "controllers", "renderers", "spectators"):
        for path in (root / package).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = [item.name for item in node.names] if isinstance(node, ast.Import) else []
                if isinstance(node, ast.ImportFrom):
                    names.append(node.module or "")
                if any(
                    name == "research" or name.startswith("research.") or ".research" in name
                    for name in names
                ):
                    violations.append(f"{path.relative_to(root)}:{node.lineno}")
    assert violations == []


def test_as8_preparation_rejects_duplicate_and_unsafe_run_names(tmp_path):
    from test_assembly import ASSEMBLY_SOURCE, write_assembly
    from agentdeck import prepare_assembly

    for bad_name in ("fixed-action-v-reasoning", "...", " "):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        root.mkdir()
        source = ASSEMBLY_SOURCE.replace("variable-action-v-reasoning", bad_name)
        with pytest.raises(ValueError):
            prepare_assembly(write_assembly(root, source))


@pytest.mark.parametrize(
    "field,value",
    [
        ("material_environment_sha256", "0" * 64),
        ("implementation_sha256", "0" * 64),
        ("schema_version", 2),
    ],
)
def test_me5_ev7_prepared_measure_fields_cannot_change_under_old_identity(
    research_case, field, value
):
    _, study, _, corpus, measure, _ = research_case
    from agentdeck import evaluate_measure

    stale = replace(measure, **{field: value})
    with pytest.raises(ValueError, match="Measure"):
        evaluate_measure(stale, corpus)
    with pytest.raises(ValueError, match="Measure"):
        derive_evidence(study, stale, corpus)


@pytest.mark.parametrize("change_during_call", [False, True])
def test_me5_actual_invocation_source_must_match_prepared_bytes(
    research_case, monkeypatch, change_during_call
):
    root, _, _, corpus, _, _ = research_case
    import agentdeck.research.evidence as evidence_module
    from agentdeck import evaluate_measure

    path = root / "measure_impl.py"
    body = (
        "from pathlib import Path\n"
        "def value(measure_input):\n"
        + (
            '    Path(__file__).write_text("def value(x): return []\\n")\n'
            if change_during_call
            else ""
        )
        + '    return [{"metric":"value","dimensions":{},"status":"available","value":1,"support":1}]\n'
    )
    path.write_text(body)
    (root / "measures.yaml").write_text(
        "schema_version: 1\nmeasures:\n  - id: value\n    implementation:\n      entrypoint: measure_impl.py:value\n"
    )
    prepared = prepare_measure(load_measure(root, "value"))
    if not change_during_call:
        original = evidence_module._validate_corpus

        def mutate_after_validation(value):
            validated = original(value)
            path.write_text(body.replace('"value":1', '"value":999'))
            return validated

        monkeypatch.setattr(evidence_module, "_validate_corpus", mutate_after_validation)
    expected_error = (
        "Measure source artifacts changed during invocation"
        if change_during_call
        else "Measure source identity changed during loading"
    )
    with pytest.raises(ValueError, match=expected_error):
        evaluate_measure(prepared, corpus)
    assert path.read_text() == (
        "def value(x): return []\n"
        if change_during_call
        else body.replace('"value":1', '"value":999')
    )


def test_as5_as11_lazy_import_must_use_sealed_artifact_bytes(tmp_path, monkeypatch):
    import agentdeck.core.assembly as module
    from test_study import ASSEMBLY_SOURCE

    root = tmp_path / "source"
    root.mkdir()
    helper = root / "helper.py"
    helper.write_text("VALUE = 1\n")
    entrypoint = root / "assembly.py"
    entrypoint.write_text(
        ASSEMBLY_SOURCE.replace(
            "def update(self, game_state, player, action, *, rng):",
            'def update(self, game_state, player, action, *, rng):\n        import helper\n        game_state["audit_source"] = helper.VALUE',
        )
    )
    prepared = module.prepare_assembly(entrypoint, artifacts=["helper.py"])
    original = module.PlayerFactory.create

    def mutate_after_preparation(factory):
        helper.write_text("VALUE = 9\n")
        return original(factory)

    monkeypatch.setattr(module.PlayerFactory, "create", mutate_after_preparation)
    with pytest.raises(module.AssemblyExecutionError, match="source identity changed"):
        module.execute_prepared_assembly(entrypoint, prepared, output_root=tmp_path / "runs")


def test_me5_invocation_lazy_helper_matches_sealed_bytes(research_case, monkeypatch):
    root, _, _, corpus, _, _ = research_case
    import agentdeck.research.evidence as evidence_module
    from agentdeck import evaluate_measure

    helper = root / "invocation_helper.py"
    helper.write_text("VALUE = 1\n")
    (root / "measure_impl.py").write_text(
        "def value(measure_input):\n"
        "    import invocation_helper\n"
        '    return [{"metric":"value","dimensions":{},"status":"available",'
        '"value":invocation_helper.VALUE,"support":1}]\n'
    )
    (root / "measures.yaml").write_text(
        "schema_version: 1\nmeasures:\n  - id: value\n    implementation:\n"
        "      entrypoint: measure_impl.py:value\n      artifacts: [invocation_helper.py]\n"
    )
    prepared = prepare_measure(load_measure(root, "value"))
    original = evidence_module._validate_corpus

    def mutate_after_validation(value):
        validated = original(value)
        helper.write_text("VALUE = 9\n")
        return validated

    monkeypatch.setattr(evidence_module, "_validate_corpus", mutate_after_validation)
    with pytest.raises(ValueError, match="Measure source artifacts changed during invocation"):
        evaluate_measure(prepared, corpus)
    assert helper.read_text() == "VALUE = 9\n"
