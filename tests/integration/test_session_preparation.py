"""Session reservation, immutable preparation history and execution provenance."""

import hashlib
import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from agentdeck import (
    AgentDeck,
    AgentDeckConfig,
    AssemblyExecutionError,
    AssemblyPreparationError,
    ConclusionPolicy,
    FixedDamageGame,
    MockPlayer,
    PlayerFactory,
    Recorder,
    SessionContext,
    execute_prepared_assembly,
    prepare_assembly,
    validate_assembly,
)
from agentdeck.core.configuration import canonical_bytes
from agentdeck.core.replay import ReplayEngine

SOURCE = """
from agentdeck import *
def create_assembly():
    return Assembly([AssemblyRun(
        name=name, game=FixedDamageGame(max_health=20, attack_damage=20),
        players=[PlayerFactory(MockPlayer, {"name": n, "actions": ["ATTACK"]}) for n in ["A", "B"]],
        matches=2, seed=42,
        session=AgentDeckConfig(concurrency=CONCURRENCY, max_turns=5,
            log_level=None, log_file_levels=[], conclusion=ConclusionPolicy(enabled=False)),
    ) for name in NAMES])
"""


def source(tmp_path, *, concurrency=1, names=("local",)):
    path = tmp_path / "assembly.py"
    path.write_text(SOURCE.replace("CONCURRENCY", str(concurrency)).replace("NAMES", repr(names)))
    return path


def read(path):
    return json.loads(path.read_bytes())


def reports(session):
    return [read(path) for path in (session.directory / "preparations").glob("*.json")]


def assert_session_record(session_root, *, batches=None):
    """Check the consumer-visible projection against independently stored facts."""
    identity = read(session_root / "session.json")
    record = read(session_root / "records" / f"{identity['session_id']}.json")
    assert (record["schema_type"], record["schema_version"]) == ("session", "1.2")
    assert (identity["schema_type"], identity["schema_version"]) == ("session_identity", 3)
    assert record["producer"] == identity["producer"]
    assert record["session_id"] == identity["session_id"]
    assert record["started_at"] == identity["started_at"]
    references = [
        *record["sources"].values(),
        *record["preparations"],
        *record["prepared_plans"],
    ]
    for ref in references:
        assert (
            hashlib.sha256((session_root / ref["path"]).read_bytes()).hexdigest() == ref["sha256"]
        )
    if (session_root / "activation.json").exists():
        activation = read(session_root / "activation.json")
        assert record["activated_at"] == activation["activated_at"]
        assert record["activation"] == {
            key: activation[key]
            for key in ("execution_mode", "configuration", "preparation")
            if key in activation
        }
    else:
        assert record["activated_at"] is record["activation"] is None
    if (session_root / "closure.json").exists():
        closure = read(session_root / "closure.json")
        assert record["status"] == "closed"
        assert record["ended_at"] == closure["closed_at"]
        assert record["failed"] is closure["failed"]
    else:
        assert record["status"] == "open"
        assert record["ended_at"] is record["failed"] is None
    if batches is not None:
        assert {ref["batch_id"] for ref in record["batches"]} == set(batches)
    return record


def test_reserve_before_failed_import_then_correct_and_execute(tmp_path, monkeypatch):
    root = tmp_path / "execution"
    session = SessionContext.reserve(root)
    initial = assert_session_record(session.directory, batches=[])
    assert initial["revision"] == 0
    assert session.record_path.name == f"{session.session_id}.json"
    identity = read(session.directory / "session.json")
    assert identity["session_id"] == session.session_id
    entry = tmp_path / "assembly.py"
    entry.write_text("raise RuntimeError('invalid draft')")
    with monkeypatch.context() as patch:
        patch.setattr(
            PlayerFactory, "create", lambda _: pytest.fail("constructed before execution")
        )
        with pytest.raises(AssemblyPreparationError):
            prepare_assembly(entry, session=session)
        blocked = assert_session_record(session.directory, batches=[])
        assert len(blocked["preparations"]) == 1
        first = (session.directory / "preparation.json").read_bytes()
        assert not read(session.directory / "preparation.json")["report"]["ready"]
        assert not list(root.rglob("batch_*.json"))
        assert not list(root.rglob("match_*.json"))
        assert not (session.directory / "activation.json").exists()
        source(tmp_path)
        report = validate_assembly(entry, session=session)
        prepared = report.prepared
        before_retry = session.record_path.read_bytes()
        session.preserve_preparation(report)  # Same observation, no duplicate revision.
        assert session.record_path.read_bytes() == before_retry
        assert len(reports(session)) == 2
    execution = execute_prepared_assembly(
        entry, prepared, output_root=root, sessions={"local": session}
    )
    assert execution.complete
    assert read(session.directory / "session.json") == identity
    assert (session.directory / "preparation.json").read_bytes() == first
    assert read(session.directory / "closure.json")["failed"] is False
    assert all(
        read(path)["metadata"]["session_id"] == session.session_id for path in execution.records
    )
    assert len(list(root.rglob("session.json"))) == 1
    assert len(reports(session)) == 3  # Valid report also associated to the executed run.
    final = assert_session_record(session.directory)
    assert len(final["preparations"]) == 3
    assert final["started_at"] <= final["activated_at"] <= final["ended_at"]


@pytest.mark.parametrize("concurrency", [1, 2])
def test_multiple_sessions_copy_same_plan_and_batch_match_replay_identity(tmp_path, concurrency):
    entry = source(tmp_path, concurrency=concurrency, names=("first", "second"))
    prepared = prepare_assembly(entry)
    execution = execute_prepared_assembly(entry, prepared, output_root=tmp_path / "execution")
    assert execution.complete and len(execution.records) == 4
    manifests = list((tmp_path / "execution").rglob("session.json"))
    assert len(manifests) == 2
    session_ids = {read(path)["session_id"] for path in manifests}
    assert len(session_ids) == 2
    receipt = read(tmp_path / "execution" / "assembly-execution.json")
    assert (receipt["schema_type"], receipt["schema_version"]) == ("assembly_execution", 1)
    assert {run["session_id"] for run in receipt["runs"]} == session_ids
    for manifest in manifests:
        envelope = read(manifest.parent / "preparation.json")
        assert envelope["session_id"] == read(manifest)["session_id"]
        assert envelope["report"]["prepared"] == prepared.as_dict()
        report = envelope["report"]
        digest = report.pop("report_sha256")
        assert hashlib.sha256(canonical_bytes(report)).hexdigest() == digest
        assert "session_id" not in report["prepared"]
        assert "assembly_id" not in report["prepared"]
        activation = read(manifest.parent / "activation.json")
        assert (activation["schema_type"], activation["schema_version"]) == (
            "session_activation",
            2,
        )
        assert activation["execution_mode"] == "prepared"
        assert activation["preparation"]["plan_sha256"] == receipt["plan_sha256"]
        assert activation["preparation"]["run_name"] == envelope["run_name"]
        assert (
            read(manifest.parent / activation["preparation"]["path"])["prepared"]
            == prepared.as_dict()
        )
        batch = read(next((manifest.parent / "records").glob("batch_*.json")))
        assert_session_record(manifest.parent, batches=[batch["batch_id"]])
        for path in (manifest.parent / "records").glob("match_*.json"):
            record = Recorder.load_match(path)
            for key, value in {
                "session_id": envelope["session_id"],
                "plan_sha256": prepared.plan_sha256,
                "run_name": envelope["run_name"],
            }.items():
                assert record["metadata"][key] == batch["metadata"][key] == value

            class Capture:
                def on_match_start(self, event):
                    assert event.data["plan_sha256"] == prepared.plan_sha256
                    assert event.data["run_name"] == envelope["run_name"]

            ReplayEngine(record).replay([Capture()], speed=0)
    # Same sealed plan can start another independent power cycle.
    repeat = execute_prepared_assembly(entry, prepared, output_root=tmp_path / "repeat")
    assert repeat.complete
    assert not session_ids.intersection(
        read(path)["metadata"]["session_id"] for path in repeat.records
    )


@pytest.mark.parametrize("failure", ["import", "changed", "player"])
def test_failures_keep_requested_plan_and_session_without_fake_matches(
    tmp_path, monkeypatch, failure
):
    entry = source(tmp_path)
    root = tmp_path / "execution"
    prepared = prepare_assembly(entry)
    expected_error = ValueError
    if failure == "import":
        entry.write_text("raise RuntimeError('broken import')")
        expected_error = AssemblyPreparationError
    elif failure == "changed":
        entry.write_text(entry.read_text().replace("max_turns=5", "max_turns=6"))
    else:
        expected_error = AssemblyExecutionError

    def construct(_):
        assert len(list(root.rglob("session.json"))) == 1
        assert len(list(root.rglob("preparation.json"))) == 1
        assert failure == "player", "source revalidation must precede construction"
        raise RuntimeError("local construction failure")

    monkeypatch.setattr(PlayerFactory, "create", construct)
    with pytest.raises(expected_error):
        execute_prepared_assembly(entry, prepared, output_root=root)
    manifest = next(root.rglob("session.json"))
    assert_session_record(manifest.parent, batches=[])
    assert (
        read(manifest.parent / "prepared" / f"{prepared.plan_sha256}.json")["prepared"]
        == prepared.as_dict()
    )
    assert not list(root.rglob("match_*.json"))
    assert not list(root.rglob("batch_*.json"))
    if failure == "player":
        assert read(manifest.parent / "closure.json")["failed"] is True
        assert read(root / "assembly-execution.json")["complete"] is False
    else:
        assert not (manifest.parent / "activation.json").exists()
        assert not (manifest.parent / "closure.json").exists()


def test_one_instance_multiple_direct_batches_has_no_plan(tmp_path):
    config = AgentDeckConfig(
        run_dir=str(tmp_path),
        seed=42,
        log_level=None,
        log_file_levels=[],
        conclusion=ConclusionPolicy(enabled=False),
    )
    session = SessionContext.create(config)
    with AgentDeck(session=session, game=FixedDamageGame(max_health=20), spectators=[]) as deck:
        assert deck.session.session_id == session.session_id
        assert deck.session.directory == session.directory
        assert "preparation" not in read(session.directory / "activation.json")
        assert read(session.directory / "activation.json")["schema_version"] == 2
        assert read(session.directory / "activation.json")["execution_mode"] == "direct"
        for _ in range(2):
            deck.play([MockPlayer(n, actions=["ATTACK"]) for n in ["A", "B"]])
        with pytest.raises(ValueError, match="Session already used"):
            AgentDeck(session=session)
        assert not (
            session.directory / "closure.json"
        ).exists()  # Rejected adopter cannot close owner.
    batches = list(Path(session.record_directory).glob("batch_*.json"))
    matches = list(Path(session.record_directory).glob("match_*.json"))
    assert len(batches) == len(matches) == 2
    assert_session_record(session.directory, batches=[read(p)["batch_id"] for p in batches])
    for path in batches + matches:
        assert read(path)["metadata"]["session_id"] == session.session_id
        assert "plan_sha256" not in read(path)["metadata"]
    with pytest.raises(ValueError, match="Session already used"):
        AgentDeck(session=session)


@pytest.mark.parametrize("kind", ["duplicate", "outside", "mismatch", "used"])
def test_invalid_reservations_rejected_before_players(tmp_path, monkeypatch, kind):
    entry = source(tmp_path, names=("first", "second"))
    root = tmp_path / "execution"
    prepared = prepare_assembly(entry)
    session = SessionContext.reserve(tmp_path / "outside" if kind == "outside" else root)
    if kind == "mismatch":
        session = SessionContext.create(AgentDeckConfig(run_dir=str(root), max_turns=999))
    if kind == "used":
        session.activate()  # No closure: an uncertain previous run cannot restart.
    sessions = {"first": session}
    if kind == "duplicate":
        sessions["second"] = session
    monkeypatch.setattr(PlayerFactory, "create", lambda _: pytest.fail("constructed"))
    with pytest.raises(ValueError):
        execute_prepared_assembly(entry, prepared, output_root=root, sessions=sessions)


def test_relative_reservation_executes_with_portable_receipt_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    entry = source(tmp_path)
    session = SessionContext.reserve("execution")
    prepared = prepare_assembly(entry, session=session)
    execution = execute_prepared_assembly(
        entry, prepared, output_root="execution", sessions={"local": session}
    )
    assert execution.complete and len(execution.records) == 2
    dispatch = read(tmp_path / "execution" / "dispatch" / "0001.json")
    assert dispatch["session_path"] == session.session_id
    assert all(path.parent == session.record_path.parent for path in execution.records)


def test_default_session_keeps_one_record_root_across_directory_changes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    with AgentDeck(session=AgentDeckConfig(log_level=None)) as deck:
        monkeypatch.chdir(other)
        result = deck.play([MockPlayer("A"), MockPlayer("B")], game=FixedDamageGame())
        assert result.recording_health["status"] == "complete"
    root = tmp_path / "agentdeck_runs" / deck.session.session_id
    assert read(root / "closure.json")["failed"] is False
    assert len(assert_session_record(root)["batches"]) == 1
    assert not (other / "agentdeck_runs").exists()


def test_prepared_policy_cannot_drift_between_binding_and_activation(tmp_path, monkeypatch):
    entry = source(tmp_path)
    root = tmp_path / "execution"
    session = SessionContext.reserve(root)
    prepared = prepare_assembly(entry)

    def change_policy(_):
        session.config.conclusion.enabled = True
        session.config.max_turns = 1
        return []

    monkeypatch.setattr(PlayerFactory, "create", lambda _: pytest.fail("Player constructed"))
    with pytest.raises(AssemblyExecutionError, match="configuration does not match prepared run"):
        execute_prepared_assembly(
            entry,
            prepared,
            output_root=root,
            sessions={"local": session},
            runtime_monitor_factory=change_policy,
        )
    assert session.read_record()["activation"] is None
    assert not (session.directory / "activation.json").exists()
    assert not list(root.rglob("batch_*.json"))
    assert not list(root.rglob("match_*.json"))


def test_session_preparation_storage_failure_is_not_success(tmp_path, monkeypatch):
    import agentdeck.core._durable_json as storage

    entry = source(tmp_path)
    session = SessionContext.reserve(tmp_path / "execution")
    monkeypatch.setattr(
        storage.os, "link", lambda *_: (_ for _ in ()).throw(OSError("disk failure"))
    )
    with pytest.raises(OSError, match="disk failure"):
        validate_assembly(entry, session=session)
    assert not (session.directory / "preparation.json").exists()


def test_corrected_plan_is_explicitly_bound_before_player_construction(tmp_path, monkeypatch):
    entry = source(tmp_path)
    root = tmp_path / "execution"
    session = SessionContext.reserve(root)
    plan_a = prepare_assembly(entry, session=session)
    first = (session.directory / "preparation.json").read_bytes()
    entry.write_text(entry.read_text().replace("max_turns=5", "max_turns=6"))
    plan_b = prepare_assembly(entry, session=session)
    assert plan_a.plan_sha256 != plan_b.plan_sha256
    source_b = entry.read_text()
    entry.write_text(source_b.replace("max_turns=6", "max_turns=7"))
    report_c = validate_assembly(entry)
    entry.write_text(source_b)

    def preserve_unused_c(_):
        # After B was revalidated, newer unused evidence must not select the plan.
        session.preserve_preparation(report_c)
        session.preserve_plan(report_c.prepared)
        return []

    def fail_construction(_):
        # The durable binding already exists before a constructor can call a provider.
        activation = read(session.directory / "activation.json")
        assert activation["session_id"] == session.session_id
        assert activation["preparation"]["plan_sha256"] == plan_b.plan_sha256
        assert activation["preparation"]["run_name"] == "local"
        record = assert_session_record(session.directory, batches=[])
        assert record["prepared_plans"][-1]["plan_sha256"] == report_c.prepared.plan_sha256
        assert record["activation"]["preparation"]["plan_sha256"] == plan_b.plan_sha256
        raise RuntimeError("fixture: failed before Batch")

    monkeypatch.setattr(PlayerFactory, "create", fail_construction)
    with pytest.raises(AssemblyExecutionError, match="failed before Batch"):
        execute_prepared_assembly(
            entry,
            plan_b,
            output_root=root,
            sessions={"local": session},
            runtime_monitor_factory=preserve_unused_c,
        )
    receipt = read(root / "assembly-execution.json")
    assert (receipt["schema_type"], receipt["schema_version"]) == ("assembly_execution", 1)
    assert receipt["plan_sha256"] == plan_b.plan_sha256
    assert receipt["runs"][0]["session_id"] == session.session_id
    assert receipt["runs"][0]["run_name"] == "local"
    assert receipt["runs"][0]["record_count"] == 0
    binding = read(session.directory / "activation.json")["preparation"]
    assert read(session.directory / binding["path"])["prepared"] == plan_b.as_dict()
    assert (session.directory / "preparation.json").read_bytes() == first
    assert read(session.directory / "preparation.json")["report"]["prepared"] == plan_a.as_dict()
    assert read(session.directory / "closure.json")["failed"] is True
    assert not list(root.rglob("batch_*.json"))
    assert not list(root.rglob("match_*.json"))
    record = assert_session_record(session.directory, batches=[])
    assert record["failed"] is True


def test_preparation_only_close_finalizes_without_inventing_activation(tmp_path):
    entry = source(tmp_path)
    session = SessionContext.reserve(tmp_path / "execution")
    prepared = prepare_assembly(entry, session=session)
    session.close()
    record = assert_session_record(session.directory, batches=[])
    assert record["activated_at"] is None and record["ended_at"] is not None
    before = {p: p.read_bytes() for p in session.directory.rglob("*.json")}
    for action in (
        lambda: AgentDeck(session=session),
        lambda: prepare_assembly(entry, session=session),
        lambda: session.preserve_plan(prepared),
        session.close,
    ):
        with pytest.raises(ValueError, match="Session already"):
            action()
    assert {p: p.read_bytes() for p in session.directory.rglob("*.json")} == before


@pytest.mark.parametrize("phase", ["preparation", "activation", "closure"])
def test_record_replace_failure_preserves_prior_projection_and_new_fact(
    tmp_path, monkeypatch, phase
):
    import agentdeck.core._durable_json as storage

    session = SessionContext.reserve(tmp_path / "execution")
    entry = source(tmp_path)
    if phase == "closure":
        session.activate()
    before = session.record_path.read_bytes()
    replace = storage.os.replace

    def fail_projection(src, dest):
        if Path(dest) == session.record_path:
            raise OSError("fixture: projection disk failure")
        return replace(src, dest)

    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "replace", fail_projection)
        action = {
            "preparation": lambda: validate_assembly(entry, session=session),
            "activation": session.activate,
            "closure": session.close,
        }[phase]
        with pytest.raises(OSError, match="projection disk failure"):
            action()
    assert session.record_path.read_bytes() == before
    assert (session.directory / f"{phase}.json").exists()
    assert not list(session.record_path.parent.glob(f".{session.record_path.name}.*"))
    if phase != "closure":
        # A later teardown must not hide the failed update with a newer incomplete index.
        with pytest.raises(RuntimeError, match="needs reconciliation"):
            session.close()
        assert session.record_path.read_bytes() == before
        assert (session.directory / "closure.json").exists()


def test_activation_projection_failure_blocks_player_construction(tmp_path, monkeypatch):
    import agentdeck.core._durable_json as storage

    entry = source(tmp_path)
    root = tmp_path / "execution"
    session = SessionContext.reserve(root)
    prepared = prepare_assembly(entry, session=session)
    replace = storage.os.replace

    def fail_activation_projection(src, dest):
        if Path(dest) == session.record_path and (session.directory / "activation.json").exists():
            raise OSError("fixture: activation projection failed")
        return replace(src, dest)

    monkeypatch.setattr(storage.os, "replace", fail_activation_projection)
    monkeypatch.setattr(PlayerFactory, "create", lambda _: pytest.fail("Player constructed"))
    with pytest.raises(AssemblyExecutionError, match="activation projection failed"):
        execute_prepared_assembly(entry, prepared, output_root=root, sessions={"local": session})
    record = read(session.record_path)
    assert record["activated_at"] is record["ended_at"] is None
    assert record["batches"] == []
    assert (session.directory / "activation.json").exists()
    assert not (session.directory / "closure.json").exists()
    assert read(root / "assembly-execution.json")["complete"] is False


def test_batch_projection_failure_is_not_swallowed_by_event_bus(tmp_path, monkeypatch):
    import agentdeck.core._durable_json as storage

    session = SessionContext.create(
        AgentDeckConfig(run_dir=str(tmp_path), seed=42, log_level=None, log_file_levels=[])
    )
    deck = AgentDeck(session=session, game=FixedDamageGame(), spectators=[])
    before = session.record_path.read_bytes()
    replace = storage.os.replace

    def fail_batch_projection(src, dest):
        if Path(dest) == session.record_path:
            raise OSError("fixture: batch projection failed")
        return replace(src, dest)

    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "replace", fail_batch_projection)
        with pytest.raises(OSError, match="batch projection failed"):
            deck.play([MockPlayer(n, actions=["ATTACK"]) for n in ["A", "B"]])
    assert session.record_path.read_bytes() == before
    assert deck.recorder.current_batch is None
    assert not list(session.directory.rglob("batch_*.json"))
    assert not list(session.directory.rglob("match_*.json"))
    with pytest.raises(RuntimeError, match="needs reconciliation"):
        deck.__exit__(RuntimeError, RuntimeError("failed"), None)


def test_abrupt_process_exit_does_not_fabricate_session_end(tmp_path):
    code = """
import os, sys
from agentdeck import AgentDeck, AgentDeckConfig
deck = AgentDeck(session=AgentDeckConfig(run_dir=sys.argv[1], log_level=None, log_file_levels=[]))
os._exit(23)
"""
    process = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)], capture_output=True, timeout=30
    )
    assert process.returncode == 23, process.stderr.decode()
    root = next(tmp_path.glob("session_*"))
    record = assert_session_record(root, batches=[])
    assert record["activated_at"] is not None
    assert record["ended_at"] is None and record["status"] == "open"
    assert not (root / "closure.json").exists()


def test_concurrent_preparations_and_readers_never_lose_refs_or_see_partial_json(tmp_path):
    session = SessionContext.reserve(tmp_path / "execution")
    report = validate_assembly(source(tmp_path))
    stop = threading.Event()
    observed = []

    def inspect_records():
        while not stop.is_set():
            record = session.read_record()
            observed.append(record["revision"])
            for ref in record["preparations"]:
                assert (
                    hashlib.sha256((session.directory / ref["path"]).read_bytes()).hexdigest()
                    == ref["sha256"]
                )

    with ThreadPoolExecutor(max_workers=5) as pool:
        reader = pool.submit(inspect_records)
        try:
            jobs = [
                pool.submit(session.preserve_preparation, report, run_name=f"r{i}")
                for i in range(16)
            ]
            for job in jobs:
                job.result(timeout=15)
        finally:
            stop.set()
        reader.result(timeout=15)
    record = assert_session_record(session.directory, batches=[])
    assert len(record["preparations"]) == 16
    assert observed and observed == sorted(observed)
    assert len(reports(session)) == 16


def test_ensuring_historical_directories_does_not_backfill_record(tmp_path):
    # Reading/ensuring a manually represented prior context is not a migration.
    session = SessionContext(
        config=AgentDeckConfig(run_dir=str(tmp_path)),
        session_id="session_old",
        started_at=1,
        log_directory=str(tmp_path / "session_old" / "logs"),
        record_directory=str(tmp_path / "session_old" / "records"),
    )
    session.ensure_directories()
    before = (session.directory / "session.json").read_bytes()
    session.ensure_directories()
    assert not session.record_path.exists()
    assert (session.directory / "session.json").read_bytes() == before


def test_reused_players_rebind_to_parallel_session_without_copying_old_cycle(tmp_path):
    players = [MockPlayer(n, actions=["ATTACK"]) for n in ["A", "B"]]
    roots = []
    originals = {}
    for concurrency in (1, 2):
        config = AgentDeckConfig(
            run_dir=str(tmp_path),
            seed=42,
            concurrency=concurrency,
            log_level=None,
            log_file_levels=[],
            conclusion=ConclusionPolicy(enabled=False),
        )
        with AgentDeck(game=FixedDamageGame(max_health=20), session=config, spectators=[]) as deck:
            deck.play(players, matches=2)
            roots.append(deck.session.directory)
        for path, content in originals.items():
            assert path.read_bytes() == content
        originals.update({p: p.read_bytes() for p in deck.session.directory.rglob("*.json")})
    assert roots[0] != roots[1]
    for root in roots:
        record = assert_session_record(root)
        assert len(record["batches"]) == 1 and record["failed"] is False
        matches = list((root / "records").glob("match_*.json"))
        assert len(matches) == 2
        assert all(read(p)["metadata"]["session_id"] == record["session_id"] for p in matches)
