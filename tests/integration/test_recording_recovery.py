"""Recovery from observed evidence, without executing or repairing historical work."""

import base64
import hashlib
import json
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from agentdeck import (
    AgentDeck,
    AgentDeckConfig,
    AssemblyExecutionError,
    ConclusionPolicy,
    FilesystemProviderCallJournal,
    FixedDamageGame,
    MockPlayer,
    PlayerFactory,
    Recorder,
    SessionContext,
    execute_prepared_assembly,
    prepare_assembly,
    validate_assembly,
)
from agentdeck.core.assembly import PreparedAssembly
from agentdeck.core.configuration import canonical_bytes

SOURCE = """from agentdeck import *
def create_assembly():
    return Assembly([AssemblyRun(name="local",
        game=FixedDamageGame(max_health=20, attack_damage=20),
        players=[PlayerFactory(MockPlayer, {"name": n, "actions": ["ATTACK"]}) for n in ["A", "B"]],
        matches=2, seed=42, session=AgentDeckConfig(max_turns=5,
            log_level=None, log_file_levels=[], conclusion=ConclusionPolicy(enabled=False)))])
"""


def read(path):
    return json.loads(Path(path).read_bytes())


def test_hard_exit_keeps_partial_batch_inspectable_in_another_process(tmp_path):
    script = """import os, sys
from agentdeck import AgentDeck, AgentDeckConfig, MockPlayer, ConclusionPolicy
from agentdeck.games.examples.hangman import HangmanGame
class Kill:
    completed = 0
    def on_match_end(self, event):
        self.completed += 1
    def on_gameplay(self, event):
        if self.completed == 1:
            os._exit(73)
with AgentDeck(game=HangmanGame(word_list=["CAT"]), spectators=[Kill()],
    session=AgentDeckConfig(run_dir=sys.argv[1], seed=42, log_level=None,
        log_file_levels=[], conclusion=ConclusionPolicy(enabled=False))) as deck:
    deck.play([MockPlayer("Local", actions=["C", "A", "T"])], matches=3)
"""
    process = subprocess.run([sys.executable, "-c", script, str(tmp_path)], capture_output=True)
    assert process.returncode == 73, process.stderr.decode()
    batch_path = next(tmp_path.rglob("batch_*.json"))
    inspection = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json,sys; from agentdeck import Recorder; "
            "print(json.dumps(Recorder.inspect_batch(sys.argv[1])))",
            str(batch_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    result = json.loads(inspection.stdout)
    assert result["status"] == "inconclusive" and result["resume_authorized"] is False
    assert [ref["state"] for ref in result["references"]] == ["fixed_available", "mutable_path"]
    batch = read(batch_path)
    assert batch["metadata"]["matches_planned"] == 3
    assert batch["metadata"]["matches_started_observed"] == 2
    assert batch["metadata"]["terminal_records_referenced"] == 1
    assert batch["metadata"]["lifecycle"]["ended_at"] is None
    assert "matches_completed" not in batch["metadata"]
    assert not list(tmp_path.rglob("closure.json"))
    partial = read(batch_path.parent / result["references"][1]["filename"])
    assert partial["ended_at"] is None
    assert any(event["type"] == "gameplay" for event in partial["events"])


@pytest.mark.parametrize("concurrency", [1, 2])
def test_completed_batch_has_verified_terminal_bytes_and_observation_scope(tmp_path, concurrency):
    class InspectStart:
        def on_batch_start(self, event):
            path = next(tmp_path.rglob("batch_*.json"))
            initial = read(path)
            assert initial["metadata"]["matches_started_observed"] == 0
            assert initial["metadata"]["lifecycle"]["status"] == "open"
            self.initial_seen = True

    observer = InspectStart()
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        spectators=[observer],
        session=AgentDeckConfig(
            run_dir=tmp_path,
            seed=42,
            concurrency=concurrency,
            log_level=None,
            log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=False),
        ),
    ) as deck:
        results = deck.play([MockPlayer(n) for n in ["A", "B"]], matches=2)
    assert observer.initial_seen
    assert results.recording_health["status"] == "complete"
    path = next(tmp_path.rglob("batch_*.json"))
    result = Recorder.inspect_batch(path)
    assert result["status"] == "closed"
    assert result["lifecycle"]["execution_status"] == "returned"
    assert "parallel_worker_events_may_be_buffered" in result["lifecycle"]["observation_scope"]
    assert [ref["state"] for ref in result["references"]] == ["fixed_available"] * 2
    batch = read(path)
    assert batch["metadata"]["matches_completed"] == 2
    assert batch["metadata"]["matches_started_observed"] == 2
    assert batch["metadata"]["terminal_records_referenced"] == 2
    # Consumer must discover edits and missing sources, never resolve another path.
    first = path.parent / result["references"][0]["filename"]
    first.write_bytes(first.read_bytes() + b"\n")
    assert Recorder.inspect_batch(path)["references"][0]["state"] == "integrity_mismatch"
    first.unlink()
    assert Recorder.inspect_batch(path)["references"][0]["state"] == "unavailable"


def test_batch_legacy_and_escaping_references_are_not_certified(tmp_path):
    source = tmp_path.parent / (tmp_path.name + "-outside.json")
    source.write_text("{}")
    path = tmp_path / "batch_old.json"
    payload = {
        "schema_type": "batch",
        "batch_id": "old",
        "metadata": {},
        "match_refs": [{"match_id": "one", "filename": "../" + source.name}],
    }
    path.write_text(json.dumps(payload))
    result = Recorder.inspect_batch(path)
    assert result["status"] == "legacy_coverage_unknown"
    assert result["references"][0]["state"] == "unavailable"
    source.unlink()


def test_atomic_batch_write_failure_keeps_prior_bytes_and_reports_delivery(tmp_path, monkeypatch):
    from agentdeck.core import recorder as module

    recorder = Recorder(output_dir=str(tmp_path))
    game, players = FixedDamageGame(), [MockPlayer("A"), MockPlayer("B")]
    recorder.on_batch_start(batch_id="b", game=game, players=players, matches=2)
    path = tmp_path / "batch_b.json"
    original = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(module.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk")))
        with pytest.raises(OSError, match="disk"):
            recorder.on_batch_end(batch_id="b", results=[], error="execution failed")
    assert path.read_bytes() == original
    assert Recorder.inspect_batch(path)["status"] == "inconclusive"
    recorder.on_batch_end(batch_id="b", results=[], error="execution failed")
    result = Recorder.inspect_batch(path)
    assert result["lifecycle"]["error"] == "execution failed"
    assert result["lifecycle"]["execution_status"] == "failed"


def test_sources_and_corrections_survive_deleted_workspace_without_import(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    entry = root / "assembly.py"
    entry.write_bytes(SOURCE.replace("\n", "\r\n").encode())
    binary = root / "data.bin"
    binary.write_bytes(b"\x00\xff\r\n")
    (root / "not-declared.txt").write_text("do not collect")
    session = SessionContext.reserve(tmp_path / "execution")
    first = validate_assembly(entry, artifacts=[binary])
    a = session.preserve_preparation(first)
    session.preserve_plan(first.prepared)
    original = a.read_bytes()
    assert session.preserve_preparation(first) == a
    fresh = validate_assembly(entry, artifacts=[binary])
    assert fresh.as_dict() == first.as_dict()  # observation time is outside portable hash
    assert session.preserve_preparation(fresh) != a
    entry.write_text(SOURCE.replace("max_turns=5", "max_turns=6"))
    binary.write_bytes(b"changed")
    second = validate_assembly(entry, artifacts=[binary])
    b = session.preserve_preparation(second, supersedes=a)
    session.preserve_plan(second.prepared)
    assert read(b)["supersedes"]["sha256"] == hashlib.sha256(original).hexdigest()
    assert read(b)["observed_at"] >= read(a)["observed_at"]
    assert a.read_bytes() == original
    assert first.prepared.plan_sha256 != second.prepared.plan_sha256
    for plan in (first.prepared, second.prepared):
        declared = {
            k: v
            for k, v in plan.as_dict().items()
            if k not in {"plan_sha256", "total_matches", "provider_requirements"}
        }
        assert hashlib.sha256(canonical_bytes(declared)).hexdigest() == plan.plan_sha256
    shutil.rmtree(root)
    with monkeypatch.context() as patch:
        patch.setattr(
            subprocess, "run", lambda *_a, **_k: pytest.fail("offline read executed a command")
        )
        restored = PreparedAssembly.from_dict(
            read(a)["report"]["prepared"],
            source_bundle=read(session.directory / read(a)["source_package_path"]),
        )
        assert restored.schema_version == 1
        sources = {item.path: item.source_bytes() for item in restored.artifacts}
        assert sources == {
            "assembly.py": SOURCE.replace("\n", "\r\n").encode(),
            "data.bin": b"\x00\xff\r\n",
        }
        assert all(
            item.inspect_source()["state"] == "fixed_available" for item in restored.artifacts
        )
        restored_b = PreparedAssembly.from_dict(
            read(b)["report"]["prepared"],
            source_bundle=read(session.directory / read(b)["source_package_path"]),
        )
        assert (
            next(item for item in restored_b.artifacts if item.path == "data.bin").source_bytes()
            == b"changed"
        )
    other = SessionContext.reserve(tmp_path / "other")
    with pytest.raises(ValueError, match="belong"):
        other.preserve_preparation(second, supersedes=a)
    a.write_bytes(original + b" ")
    with pytest.raises(ValueError, match="registered observation"):
        session.preserve_preparation(second, supersedes=a)
    altered = read(a)
    altered["report"]["ready"] = False
    a.write_text(json.dumps(altered))
    with pytest.raises(ValueError, match="integrity"):
        session.preserve_preparation(second, supersedes=a)


def test_missing_and_tampered_preserved_sources_never_read_workspace(tmp_path):
    entry = tmp_path / "assembly.py"
    entry.write_text(SOURCE)
    artifact = prepare_assembly(entry).artifacts[0]
    for corrupt in ("!invalid-base64", base64.b64encode(b"wrong").decode()):
        assert (
            replace(artifact, content_base64=corrupt).inspect_source()["state"]
            == "integrity_mismatch"
        )
    legacy = replace(artifact, content_base64=None)
    assert "content_base64" not in legacy.as_dict()
    assert legacy.inspect_source()["state"] == "unavailable"
    with pytest.raises(FileNotFoundError):
        legacy.source_bytes()  # File still exists; must not use it as substitute evidence.


def test_attempt_receipt_identifies_construction_failure_and_plan(tmp_path, monkeypatch):
    entry = tmp_path / "assembly.py"
    entry.write_text(SOURCE)
    plan = prepare_assembly(entry)

    def fail(_):
        raise RuntimeError("constructor fixture")

    monkeypatch.setattr(PlayerFactory, "create", fail)
    root = tmp_path / "execution"
    with pytest.raises(AssemblyExecutionError):
        execute_prepared_assembly(entry, plan, output_root=root)
    receipt = read(root / "assembly-execution.json")
    run = receipt["runs"][0]
    assert run["error_stage"] == "player_construction"
    assert run["attempt_started_at"] <= run["receipt_observed_at"]
    assert receipt["plan_sha256"] == plan.plan_sha256 and not receipt["complete"]
    activation = read(next(root.rglob("activation.json")))
    assert activation["preparation"]["plan_sha256"] == plan.plan_sha256
    assert read(next(root.rglob("closure.json")))["failed"] is True
    assert not list(root.rglob("batch_*.json"))


def test_dispatch_timestamps_are_local_observations_not_a_terminal_outcome(tmp_path, monkeypatch):
    from agentdeck.core import provider_call_journal as module

    times = iter([10.0, 11.0, 12.0, 13.0, 14.0, 15.0])
    monkeypatch.setattr(module.time, "time", lambda: next(times))
    journal = FilesystemProviderCallJournal(tmp_path)
    journal.begin_attempt(call_id="unknown", attempt_index=1, intent={})
    journal.mark_dispatch_started(call_id="unknown", attempt_index=1, sdk_request={})
    entry = FilesystemProviderCallJournal(tmp_path).entries()[0]
    assert entry["observed_times"] == {"intent_committed": 10.0, "dispatch_started": 11.0}
    assert entry["state"] == "dispatch_started" and "result" not in entry
    journal.commit_error(call_id="unknown", attempt_index=1, error={"type": "timeout"})
    assert journal.entries()[0]["provider_outcome"] == "unknown"
    journal.begin_attempt(call_id="returned", attempt_index=1, intent={})
    journal.mark_dispatch_started(call_id="returned", attempt_index=1, sdk_request={})
    journal.commit_response(
        call_id="returned",
        attempt_index=1,
        provider_call={"call_id": "returned", "sdk_request": {}},
        usage_info={},
    )
    by_id = {item["call_id"]: item for item in journal.entries()}
    assert by_id["unknown"]["observed_times"]["attempt_failed"] == 12.0
    assert by_id["returned"]["observed_times"] == {
        "intent_committed": 13.0,
        "dispatch_started": 14.0,
        "response_committed": 15.0,
    }
    # Removing times simulates old entries. Reading does not backfill timestamps.
    for path in tmp_path.glob("attempt_*.json"):
        data = read(path)
        data.pop("observed_times")
        data.pop("timing_basis")
        data["schema_version"] = "0.1"
        path.write_text(json.dumps(data))
    assert all("observed_times" not in item for item in journal.entries())


def test_batch_end_write_failure_reaches_caller_without_replaying_matches(tmp_path, monkeypatch):
    original = Recorder._atomic_write

    def fail_terminal(self, path, payload, **kwargs):
        if (
            payload.get("schema_type") == "batch"
            and payload["metadata"]["lifecycle"]["status"] == "closed"
        ):
            raise OSError("fixture terminal Batch delivery")
        return original(self, path, payload, **kwargs)

    monkeypatch.setattr(Recorder, "_atomic_write", fail_terminal)
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        spectators=[],
        session=AgentDeckConfig(
            run_dir=tmp_path,
            seed=42,
            log_level=None,
            log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=False),
        ),
    ) as deck:
        results = deck.play([MockPlayer(n) for n in ["A", "B"]], matches=2)
    assert len(results) == 2
    assert results.recording_health["status"] != "complete"
    assert "fixture terminal Batch delivery" in json.dumps(results.recording_health)
    assert len(list(tmp_path.rglob("match_*.json"))) == 2  # no rerun
    path = next(tmp_path.rglob("batch_*.json"))
    inspection = Recorder.inspect_batch(path)
    assert inspection["status"] == "inconclusive"
    assert [ref["state"] for ref in inspection["references"]] == ["fixed_available"] * 2
    # Session shutdown succeeded; it must not erase the separate delivery failure.
    assert read(next(tmp_path.rglob("closure.json")))["failed"] is False


def test_identity_only_plan_revalidation_preserves_sources_without_changing_plan(tmp_path):
    entry = tmp_path / "assembly.py"
    entry.write_text(SOURCE)
    original = prepare_assembly(entry)
    imported = PreparedAssembly.from_dict(original.as_dict())
    assert imported == original
    assert all(item.inspect_source()["state"] == "unavailable" for item in imported.artifacts)
    session = SessionContext.reserve(tmp_path / "execution")
    stored = session.preserve_plan(imported)
    before = stored.read_bytes()
    assert not (session.directory / read(stored)["source_package_path"]).exists()
    result = execute_prepared_assembly(
        entry, imported, output_root=tmp_path / "execution", sessions={"local": session}
    )
    assert result.complete and stored.read_bytes() == before
    bundle = read(session.directory / read(stored)["source_package_path"])
    restored = PreparedAssembly.from_dict(read(stored)["prepared"], source_bundle=bundle)
    assert restored.artifacts[0].source_bytes() == entry.read_bytes()
    run = result.runs[0]
    assert run.attempt_started_at <= run.receipt_observed_at and run.error_stage is None


def test_source_bundle_must_bind_to_exact_plan_and_manifest(tmp_path):
    entry = tmp_path / "assembly.py"
    entry.write_text(SOURCE)
    plan = prepare_assembly(entry)
    forged_plan = plan.as_dict()
    forged_plan["artifacts"][0]["sha256"] = hashlib.sha256(b"forged").hexdigest()
    forged_plan["artifacts"][0]["size"] = len(b"forged")
    forged_bundle = plan.source_bundle()
    forged_bundle["artifacts"][0].update(forged_plan["artifacts"][0])
    forged_bundle["artifacts"][0]["content_base64"] = base64.b64encode(b"forged").decode()
    with pytest.raises(ValueError, match="Prepared plan integrity"):
        PreparedAssembly.from_dict(forged_plan, source_bundle=forged_bundle)
    bundle = plan.source_bundle()
    bundle["plan_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="plan/schema"):
        PreparedAssembly.from_dict(plan.as_dict(), source_bundle=bundle)
    bundle = plan.source_bundle()
    bundle["artifacts"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="identity"):
        PreparedAssembly.from_dict(plan.as_dict(), source_bundle=bundle)
    bundle = plan.source_bundle()
    bundle["artifacts"].append(bundle["artifacts"][0])
    with pytest.raises(ValueError, match="manifest"):
        PreparedAssembly.from_dict(plan.as_dict(), source_bundle=bundle)


def test_terminal_reference_mismatch_reaches_delivery_health(tmp_path):
    class TamperAfterRecording:
        def on_match_end(self, event):
            path = next(tmp_path.rglob("match_*.json"))
            # Valid JSON and outcome: only the preserved byte identity detects it.
            path.write_bytes(path.read_bytes() + b"\n")

    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        spectators=[TamperAfterRecording()],
        session=AgentDeckConfig(
            run_dir=tmp_path,
            seed=42,
            log_level=None,
            log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=False),
        ),
    ) as deck:
        results = deck.play([MockPlayer(n) for n in ["A", "B"]], matches=1)
    assert len(results) == 1 and results.recording_health["status"] == "incomplete"
    assert "terminal reference integrity" in json.dumps(results.recording_health)
    assert len(list(tmp_path.rglob("match_*.json"))) == 1
