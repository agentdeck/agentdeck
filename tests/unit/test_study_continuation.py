"""Continuation acceptance: immutable attempts, admission, and process recovery."""

import json
import subprocess
import sys
from dataclasses import replace

import pytest

from agentdeck import (
    PlayerFactory,
    StudyExecutionError,
    execute_prepared_study,
    prepare_study,
    select_study,
)
from agentdeck.core._execution_files import execution_lock
from agentdeck.research import build_record_corpus, load_study_execution
from agentdeck.research._canonical import sha256_json
from agentdeck.research.continuation import (
    continue_prepared_study,
    plan_study_continuation,
    recover_study_execution,
    validate_study_execution_chain,
)
from test_study import ASSEMBLY_SOURCE, study_payload, write_study


def interrupted(tmp_path, monkeypatch, *, recorded=False):
    source = ASSEMBLY_SOURCE.replace("matches=2", "matches=1") if recorded else ASSEMBLY_SOURCE
    manifest = write_study(tmp_path / "study", assembly=source)
    prepared = prepare_study(manifest)
    original = PlayerFactory.create

    def fail(factory):
        if recorded:
            player = original(factory)
            player.actions = ["INVALID"]
            return player
        raise RuntimeError("constructor interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(PlayerFactory, "create", fail)
        with pytest.raises(StudyExecutionError) as raised:
            execute_prepared_study(
                manifest,
                prepared,
                select_study(prepared, all_groups=True),
                output_root=tmp_path / "runs",
            )
    return manifest, prepared, raised.value.execution


def test_never_started_multimatch_run_preserves_original_seeds_and_history(tmp_path, monkeypatch):
    manifest, prepared, original = interrupted(tmp_path, monkeypatch)
    before = original.receipt_path.read_bytes()
    plan = plan_study_continuation(prepared, [original])
    assert dict(plan.run_selection) == {"main": ("full",)}
    assert plan.blocked_runs[0].assembly_run == "partial"
    assert plan.blocked_runs[0].unresolved_match_indices == (0, 1)

    continued = continue_prepared_study(
        manifest, prepared, [original], output_root=tmp_path / "runs"
    )
    assert continued.complete
    assert continued.as_dict()["schema_version"] == 2
    assert [
        (record.assembly_run, record.match_index, record.effective_seed)
        for record in continued.records
    ] == [("full", 0, 11), ("full", 1, 12)]
    assert original.receipt_path.read_bytes() == before
    assert load_study_execution(continued.receipt_path) == continued
    assert validate_study_execution_chain(prepared, [continued, original]) == (original, continued)
    assert not plan_study_continuation(prepared, [original, continued]).run_selection
    corpus = build_record_corpus(
        prepared, cell_ids=("partial", "full"), study_executions=[original, continued]
    )
    assert not corpus.complete  # An attempted run without observations remains missing.


def test_failure_observation_and_continuation_compose_without_rewriting_origin(
    tmp_path, monkeypatch
):
    manifest, prepared, original = interrupted(tmp_path, monkeypatch, recorded=True)
    assert len(original.records) == 1
    original_bytes = original.records[0].path.read_bytes()
    continued = continue_prepared_study(
        manifest, prepared, [original], output_root=tmp_path / "runs"
    )
    corpus = build_record_corpus(
        prepared, cell_ids=("partial", "full"), study_executions=[continued, original]
    )
    assert corpus.complete
    assert {record.source_identity for record in corpus.records} == {
        original.execution_sha256,
        continued.execution_sha256,
    }
    assert original.records[0].path.read_bytes() == original_bytes
    assert any(diagnostic.code == "corpus.observed-failure" for diagnostic in corpus.diagnostics)


def test_stale_parent_and_bad_ancestry_fail_before_player_construction(tmp_path, monkeypatch):
    manifest, prepared, original = interrupted(tmp_path, monkeypatch)
    continued = continue_prepared_study(
        manifest, prepared, [original], output_root=tmp_path / "runs"
    )
    monkeypatch.setattr(
        PlayerFactory, "create", lambda _: pytest.fail("duplicate Player construction")
    )
    with pytest.raises(ValueError, match="already claimed"):
        continue_prepared_study(manifest, prepared, [original], output_root=tmp_path / "runs")
    with pytest.raises(ValueError, match="ancestry is missing"):
        validate_study_execution_chain(prepared, [continued])
    with pytest.raises(ValueError, match="duplicate receipts"):
        validate_study_execution_chain(prepared, [original, original])
    changed = replace(continued, run_selection={"main": ("partial", "full")}, execution_sha256="")
    changed = replace(changed, execution_sha256=sha256_json(changed.identity_payload()))
    with pytest.raises(ValueError, match="never-attempted remainder"):
        validate_study_execution_chain(prepared, [original, changed])


def test_tampered_records_and_changed_source_fail_before_new_players(tmp_path, monkeypatch):
    manifest, prepared, original = interrupted(tmp_path, monkeypatch, recorded=True)
    monkeypatch.setattr(
        PlayerFactory, "create", lambda _: pytest.fail("Player construction before validation")
    )
    record = original.records[0].path
    before = record.read_bytes()
    record.write_bytes(before + b" ")
    with pytest.raises(ValueError, match="bytes changed"):
        continue_prepared_study(manifest, prepared, [original], output_root=tmp_path / "runs")
    record.write_bytes(before)
    assembly = manifest.parent / "assembly.py"
    assembly.write_text(assembly.read_text() + "\nCHANGED = True\n")
    with pytest.raises(ValueError, match="changed before continuation"):
        continue_prepared_study(manifest, prepared, [original], output_root=tmp_path / "runs")


def test_two_processes_claim_one_continuation_without_duplicate_dispatch(tmp_path, monkeypatch):
    manifest, prepared, original = interrupted(tmp_path, monkeypatch)
    script = """
import sys
from agentdeck import prepare_study, load_study_execution
from agentdeck.research.continuation import continue_prepared_study
try:
    result = continue_prepared_study(sys.argv[1], prepare_study(sys.argv[1]),
        [load_study_execution(sys.argv[2])], output_root=sys.argv[3])
except ValueError as exc:
    assert 'already claimed' in str(exc), str(exc)
    sys.exit(3)
"""
    command = [
        sys.executable,
        "-c",
        script,
        str(manifest),
        str(original.receipt_path),
        str(tmp_path / "children"),
    ]
    processes = [
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(2)
    ]
    results = [(process.communicate(timeout=45), process.returncode) for process in processes]
    assert sorted(code for _, code in results) == [0, 3], results
    records = list((tmp_path / "children").glob("**/records/match_*.json"))
    assert len(records) == 2  # Only one original two-match run was dispatched.


def test_process_death_marker_recovery_blocks_attempted_run_and_checks_active_writer(tmp_path):
    manifest = write_study(tmp_path / "study")
    prepared = prepare_study(manifest)
    script = """
import os, sys
from agentdeck import PlayerFactory, prepare_study, select_study, execute_prepared_study
prepared = prepare_study(sys.argv[1])
PlayerFactory.create = lambda self: os._exit(79)
execute_prepared_study(sys.argv[1], prepared, select_study(prepared, all_groups=True), output_root=sys.argv[2])
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(manifest), str(tmp_path / "runs")],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 79, result.stderr
    root = next((tmp_path / "runs" / prepared.definition.id).iterdir())
    assert not (root / "execution.json").exists()
    with execution_lock(root):
        with pytest.raises(ValueError, match="writer is active"):
            recover_study_execution(root, prepared)
    recovered = recover_study_execution(root, prepared)
    assert not recovered.complete
    assert recovered.groups[0].runs[0].assembly_run == "partial"
    assert recovered.groups[0].cost_usd is None
    assembly_receipt = json.loads(next(root.glob("**/assembly-execution.json")).read_text())
    marker = json.loads(next(root.glob("**/assembly-output/dispatch/0001.json")).read_text())
    assert assembly_receipt["schema_version"] == 1
    assert assembly_receipt["runs"][0]["session_id"] == marker["session_id"]
    assert assembly_receipt["runs"][0]["attempt_started_at"] == marker["attempt_started_at"]
    assert assembly_receipt["runs"][0]["error_stage"] == "interrupted"
    custody = assembly_receipt["runs"][0]["provider_call_custody"]
    assert custody["attempts"] == custody["outcome_unknown"] == 0
    assert assembly_receipt["usage"]["calls"] == 0
    assert custody["availability"] == "unavailable_after_interruption"
    assert not recovered.records
    assert recover_study_execution(root, prepared) == recovered
    continued = continue_prepared_study(
        manifest, prepared, [recovered], output_root=tmp_path / "runs"
    )
    assert continued.complete
    assert {record.assembly_run for record in continued.records} == {"full"}


def test_missing_dispatch_marker_fails_closed(tmp_path):
    manifest = write_study(tmp_path / "study")
    prepared = prepare_study(manifest)
    script = """
import os, sys
from agentdeck import PlayerFactory, prepare_study, select_study, execute_prepared_study
p = prepare_study(sys.argv[1])
PlayerFactory.create = lambda self: os._exit(79)
execute_prepared_study(sys.argv[1], p, select_study(p, all_groups=True), output_root=sys.argv[2])
"""
    subprocess.run(
        [sys.executable, "-c", script, str(manifest), str(tmp_path / "runs")],
        capture_output=True,
        timeout=45,
    )
    root = next((tmp_path / "runs" / prepared.definition.id).iterdir())
    next(root.glob("execution-groups/main/assembly-output/dispatch/*.json")).unlink()
    with pytest.raises(ValueError, match="no intact dispatch frontier"):
        recover_study_execution(root, prepared)


def test_dispatch_marker_failure_preserves_previous_completed_attempts(tmp_path, monkeypatch):
    import agentdeck.core.assembly as assembly

    manifest = write_study(tmp_path / "study")
    prepared = prepare_study(manifest)
    write = assembly.write_execution_artifact

    def fail_second_marker(path, value):
        if path.name == "0002.json":
            raise OSError("dispatch filesystem failed")
        write(path, value)

    monkeypatch.setattr(assembly, "write_execution_artifact", fail_second_marker)
    with pytest.raises(StudyExecutionError) as raised:
        execute_prepared_study(
            manifest,
            prepared,
            select_study(prepared, all_groups=True),
            output_root=tmp_path / "runs",
        )
    partial = raised.value.execution
    assert [run.assembly_run for run in partial.groups[0].runs] == ["partial", "full"]
    assert partial.groups[0].runs[0].complete
    assert len(partial.records) == 2
    assert not plan_study_continuation(prepared, [partial]).run_selection


def test_assembly_terminal_write_failure_never_erases_attempted_runs(tmp_path, monkeypatch):
    import agentdeck.core.assembly as assembly

    manifest = write_study(tmp_path / "study")
    prepared = prepare_study(manifest)

    def fail_receipt(*_args):
        raise OSError("terminal filesystem failed")

    monkeypatch.setattr(assembly, "_persist_execution_receipt", fail_receipt)
    with pytest.raises(StudyExecutionError) as raised:
        execute_prepared_study(
            manifest,
            prepared,
            select_study(prepared, all_groups=True),
            output_root=tmp_path / "runs",
        )
    partial = raised.value.execution
    assert len(partial.records) == 4
    assert not plan_study_continuation(prepared, [partial]).run_selection


def test_unexpected_post_dispatch_error_leaves_recoverable_pending_history(tmp_path, monkeypatch):
    import agentdeck.core.assembly as assembly

    manifest = write_study(tmp_path / "study")
    prepared = prepare_study(manifest)

    def fail_custody(**_kwargs):
        raise OSError("custody read failed after execution")

    with monkeypatch.context() as patch:
        patch.setattr(assembly, "_provider_call_custody_summary", fail_custody)
        with pytest.raises(StudyExecutionError, match="recover the pending Study") as raised:
            execute_prepared_study(
                manifest,
                prepared,
                select_study(prepared, all_groups=True),
                output_root=tmp_path / "runs",
            )
    assert raised.value.execution is None
    root = next((tmp_path / "runs" / prepared.definition.id).iterdir())
    assert not (root / "execution.json").exists()
    recovered = recover_study_execution(root, prepared)
    assert len(recovered.records) == 2
    assert dict(plan_study_continuation(prepared, [recovered]).run_selection) == {"main": ("full",)}
    continued = continue_prepared_study(
        manifest, prepared, [recovered], output_root=tmp_path / "runs"
    )
    assert len(continued.records) == 2


def test_recovery_retains_completed_prefix_before_process_dies_in_next_run(tmp_path):
    manifest = write_study(tmp_path / "study")
    prepared = prepare_study(manifest)
    script = """
import os, sys
from agentdeck import PlayerFactory, prepare_study, select_study, execute_prepared_study
p = prepare_study(sys.argv[1])
original = PlayerFactory.create
count = 0
def create(self):
    global count
    count += 1
    if count == 2:
        os._exit(79)
    return original(self)
PlayerFactory.create = create
execute_prepared_study(sys.argv[1], p, select_study(p, all_groups=True), output_root=sys.argv[2])
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(manifest), str(tmp_path / "runs")],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 79, result.stderr
    root = next((tmp_path / "runs" / prepared.definition.id).iterdir())
    before = {path: path.read_bytes() for path in root.glob("**/records/match_*.json")}
    recovered = recover_study_execution(root, prepared)
    assert [run.complete for run in recovered.groups[0].runs] == [True, False]
    assert len(recovered.records) == 2
    assert all(path.read_bytes() == payload for path, payload in before.items())
    assert not plan_study_continuation(prepared, [recovered]).run_selection


def test_continuation_crash_recovers_with_original_admission_claim(tmp_path, monkeypatch):
    manifest, prepared, original = interrupted(tmp_path, monkeypatch)
    script = """
import os, sys
from agentdeck import PlayerFactory, prepare_study, load_study_execution
from agentdeck.research.continuation import continue_prepared_study
PlayerFactory.create = lambda self: os._exit(79)
continue_prepared_study(sys.argv[1], prepare_study(sys.argv[1]),
    [load_study_execution(sys.argv[2])], output_root=sys.argv[3])
"""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(manifest),
            str(original.receipt_path),
            str(tmp_path / "children"),
        ],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 79, result.stderr
    root = next((tmp_path / "children" / prepared.definition.id).iterdir())
    recovered = recover_study_execution(root, prepared)
    assert recovered.continuation_of == (original.execution_sha256,)
    assert not recovered.complete
    assert recovered.groups[0].runs[0].assembly_run == "full"
    assert recover_study_execution(root, prepared) == recovered
    assert not plan_study_continuation(prepared, [original, recovered]).run_selection


def test_shortened_receipt_cannot_hide_durable_dispatch_history(tmp_path, monkeypatch):
    _, prepared, original = interrupted(tmp_path, monkeypatch)
    forged = replace(original, groups=(), execution_sha256="")
    forged = replace(forged, execution_sha256=sha256_json(forged.identity_payload()))
    with pytest.raises(ValueError, match="contradicts its durable Assembly dispatch frontier"):
        plan_study_continuation(prepared, [forged])


def test_existing_claim_on_one_tip_does_not_strand_another_disjoint_tip(tmp_path, monkeypatch):
    payload = study_payload()
    payload["execution_groups"].append({"id": "other", "phase": "p1", "entrypoint": "assembly.py"})
    payload["cells"].extend(
        [
            {**cell, "id": cell["id"] + "-other", "execution_group": "other"}
            for cell in tuple(payload["cells"])
        ]
    )
    manifest = write_study(tmp_path / "study", payload=payload)
    prepared = prepare_study(manifest)
    parents = []

    def fail_create(_factory):
        raise RuntimeError("constructor interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(PlayerFactory, "create", fail_create)
        for group in ("main", "other"):
            with pytest.raises(StudyExecutionError) as raised:
                execute_prepared_study(
                    manifest,
                    prepared,
                    select_study(prepared, execution_group_ids=(group,)),
                    output_root=tmp_path / "runs",
                )
            parents.append(raised.value.execution)
    continue_prepared_study(manifest, prepared, [parents[1]], output_root=tmp_path / "runs")
    with pytest.raises(ValueError, match="already claimed"):
        continue_prepared_study(manifest, prepared, parents, output_root=tmp_path / "runs")
    assert not (parents[0].execution_root / "continuation-claim.json").exists()
    assert continue_prepared_study(
        manifest, prepared, [parents[0]], output_root=tmp_path / "runs"
    ).complete


def test_pending_continuation_copy_cannot_bypass_claimed_execution_root(tmp_path, monkeypatch):
    import shutil
    from pathlib import Path

    from agentdeck.research import execution as execution_module

    manifest, prepared, original = interrupted(tmp_path, monkeypatch)
    backup = tmp_path / "pending-backup"
    captured = []
    write = execution_module.write_json_once

    class StopBeforeGroup(BaseException):
        pass

    def snapshot_before_group(path, value):
        if path.name == "prepared-assembly.json":
            root = path.parents[2]
            # The live OS lock is not portable evidence and Windows denies reading it.
            # Preserve every durable file, including the unchanged pending descriptor.
            shutil.copytree(
                root,
                backup,
                ignore=lambda directory, _names: (
                    (".execution.lock",) if Path(directory) == root else ()
                ),
            )
            captured.append(root)
            raise StopBeforeGroup()
        return write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(execution_module, "write_json_once", snapshot_before_group)
        with pytest.raises(StopBeforeGroup):
            continue_prepared_study(
                manifest, prepared, [original], output_root=tmp_path / "children"
            )
    assert len(captured) == 1
    # A copied pending descriptor cannot supply the OS lock named by the parent's
    # admission claim. The original writer may still be using that authority.
    with execution_lock(captured[0]):
        with pytest.raises(ValueError, match="admission claim|execution root"):
            recover_study_execution(backup, prepared)
    assert not (backup / "execution.json").exists()
    recovered = recover_study_execution(captured[0], prepared)
    assert not recovered.groups
    assert plan_study_continuation(prepared, [original, recovered]).run_selection
