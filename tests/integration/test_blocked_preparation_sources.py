"""A rejected preparation keeps its observed inputs without becoming a plan."""

import base64
import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from agentdeck import PlayerFactory, SessionContext, validate_assembly
from agentdeck.core.assembly import PreparationReport, PreparedAssembly

SOURCE = """from agentdeck import *
def create_assembly():
    return Assembly([AssemblyRun(name="local", game=FixedDamageGame(),
        players=[PlayerFactory(MockPlayer, {"name": n}) for n in ["A", "B"]],
        matches=1, session=AgentDeckConfig(first_player_policy="fixed",
            fixed_first_player_index=0, log_file_levels=[]))])
"""


def read(path):
    return json.loads(Path(path).read_bytes())


@pytest.mark.parametrize("failure", ["import", "configuration"])
def test_blocked_a_corrected_to_b_keeps_original_sources_after_deletion(
    tmp_path, monkeypatch, failure
):
    monkeypatch.setattr(PlayerFactory, "create", lambda *_: pytest.fail("Player constructed"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    entry = workspace / "assembly.py"
    invalid = (
        (
            "raise RuntimeError('invalid draft A')\n"
            if failure == "import"
            else SOURCE.replace("fixed_first_player_index=0", "fixed_first_player_index=2")
        )
        .replace("\n", "\r\n")
        .encode()
    )
    entry.write_bytes(invalid)
    binary = workspace / "declared.bin"
    binary.write_bytes(b"\x00\xff\r\n")
    (workspace / "unrelated.txt").write_text("not an input")
    session = SessionContext.reserve(tmp_path / "execution")
    a = validate_assembly(entry, artifacts=[binary], session=session)
    assert not a.ready and a.prepared is None
    assert (a.configuration is None) == (failure == "import")
    path_a = session.preserve_preparation(a)
    original = path_a.read_bytes()
    entry.write_bytes(SOURCE.encode("utf-8"))
    binary.write_bytes(b"corrected B")
    b = validate_assembly(entry, artifacts=[binary])
    assert b.ready
    path_b = session.preserve_preparation(b, supersedes=path_a)
    shutil.rmtree(workspace)
    envelope_a = read(path_a)
    bundle_a = read(session.directory / envelope_a["source_package_path"])
    restored = PreparationReport.read_sources(envelope_a["report"], source_bundle=bundle_a)
    assert {item.path: item.source_bytes() for item in restored} == {
        "assembly.py": invalid,
        "declared.bin": b"\x00\xff\r\n",
    }
    assert all(item.inspect_source()["state"] == "fixed_available" for item in restored)
    assert "plan_sha256" not in bundle_a
    assert read(path_a)["report"]["prepared"] is None and path_a.read_bytes() == original
    assert read(path_b)["supersedes"]["sha256"] == hashlib.sha256(original).hexdigest()
    assert session.preserve_preparation(a) == path_a  # no late workspace read
    restored_b = PreparedAssembly.from_dict(
        read(path_b)["report"]["prepared"],
        source_bundle=read(session.directory / read(path_b)["source_package_path"]),
    )
    assert {item.path: item.source_bytes() for item in restored_b.artifacts} == {
        "assembly.py": SOURCE.encode("utf-8"),
        "declared.bin": b"corrected B",
    }
    assert not list(session.directory.rglob("batch_*.json"))
    assert not list(session.directory.rglob("match_*.json"))
    assert not (session.directory / "activation.json").exists()
    assert read(session.record_path)["prepared_plans"] == []


def test_capture_survives_import_mutation_and_missing_or_external_inputs(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    entry = workspace / "assembly.py"
    original = (
        "from pathlib import Path\n"
        "Path(__file__).write_text('changed during import')\n"
        "raise RuntimeError('failed after mutation')\n"
    ).encode()
    entry.write_bytes(original)
    session = SessionContext.reserve(tmp_path / "execution")
    a = validate_assembly(entry)
    assert entry.read_bytes() != original  # failure happened after the snapshot
    entry.unlink()
    path = session.preserve_preparation(a)
    recovered = PreparationReport.read_sources(
        read(path)["report"],
        source_bundle=read(session.directory / read(path)["source_package_path"]),
    )
    assert recovered[0].source_bytes() == original
    assert a.inputs["source_capture"]["basis"] == "disk_snapshot_before_import"

    # An unreadable input sorting before the entrypoint must not hide readable ones.
    entry.write_text(SOURCE)
    (workspace / "z.bin").write_bytes(b"readable")
    external = tmp_path / "outside.txt"
    external.write_text("do not collect")
    b = validate_assembly(entry, artifacts=["a-missing.txt", "z.bin", external])
    assert not b.ready and b.configuration is None
    assert {item.path for item in b.captured_sources} == {"assembly.py", "z.bin"}
    assert len(b.inputs["source_capture"]["unavailable"]) == 2
    assert external.read_text() not in json.dumps(b.source_bundle())
    shutil.rmtree(workspace)
    path_b = session.preserve_preparation(b)
    bundle = read(session.directory / read(path_b)["source_package_path"])
    assert len(PreparationReport.read_sources(b.as_dict(), source_bundle=bundle)) == 2


def test_blocked_bundle_missing_mismatched_or_corrupt_is_not_current_source(tmp_path):
    entry = tmp_path / "assembly.py"
    entry.write_text("raise RuntimeError('A')\n")
    a = validate_assembly(entry)
    entry.write_text("raise RuntimeError('B')\n")
    b = validate_assembly(entry)
    missing = PreparationReport.read_sources(a.as_dict())
    assert missing[0].inspect_source()["state"] == "unavailable"
    with pytest.raises(FileNotFoundError):
        missing[0].source_bytes()
    with pytest.raises(ValueError, match="binding"):
        PreparationReport.read_sources(a.as_dict(), source_bundle=b.source_bundle())
    for field, value in [("schema_type", "another_kind"), ("schema_version", 99)]:
        bad = a.source_bundle()
        bad[field] = value
        with pytest.raises(ValueError, match="binding"):
            PreparationReport.read_sources(a.as_dict(), source_bundle=bad)
    for entries in ([], a.source_bundle()["artifacts"] * 2):
        bad = a.source_bundle()
        bad["artifacts"] = entries
        with pytest.raises(ValueError, match="manifest"):
            PreparationReport.read_sources(a.as_dict(), source_bundle=bad)
    bad = a.source_bundle()
    bad["artifacts"][0]["sha256"] = "f" * 64
    with pytest.raises(ValueError, match="identity"):
        PreparationReport.read_sources(a.as_dict(), source_bundle=bad)
    forged_report = copy.deepcopy(a.as_dict())
    forged_report["inputs"]["artifacts"][0]["sha256"] = "f" * 64
    with pytest.raises(ValueError, match="report integrity"):
        PreparationReport.read_sources(forged_report, source_bundle=bad)
    bad = a.source_bundle()
    bad["artifacts"][0]["content_base64"] = base64.b64encode(b"tampered").decode()
    assert (
        PreparationReport.read_sources(a.as_dict(), source_bundle=bad)[0].inspect_source()["state"]
        == "integrity_mismatch"
    )


def test_failed_bundle_write_cannot_publish_a_preparation_reference(tmp_path, monkeypatch):
    from agentdeck.core import session as module

    entry = tmp_path / "assembly.py"
    entry.write_text("raise RuntimeError('A')\n")
    a = validate_assembly(entry)
    session = SessionContext.reserve(tmp_path / "execution")
    original = session.record_path.read_bytes()
    real_write = module.write_once

    def fail_source(path, *args, **kwargs):
        if path.parent.name == "preparation_sources":
            raise OSError("source storage failed")
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(module, "write_once", fail_source)
    with pytest.raises(OSError, match="source storage failed"):
        session.preserve_preparation(a)
    assert session.record_path.read_bytes() == original
    assert not (session.directory / "preparation.json").exists()
    assert not list((session.directory / "preparations").glob("*.json"))


def test_blocked_configuration_keeps_automatically_discovered_template(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    entry = workspace / "assembly.py"
    entry.write_text(
        "from pathlib import Path\n"
        + SOURCE.replace('{"name": n}', '{"name": n, "turn_template": Path("turn.txt")}').replace(
            "fixed_first_player_index=0", "fixed_first_player_index=2"
        )
    )
    raw = b"Prompt A\r\n{game_view}\r\n{controller_format}\r\n"
    (workspace / "turn.txt").write_bytes(raw)
    report = validate_assembly(entry)
    assert report.prepared is None and report.configuration is not None
    assert report.inputs["source_capture"]["unavailable"] == ()
    shutil.rmtree(workspace)
    session = SessionContext.reserve(tmp_path / "execution")
    path = session.preserve_preparation(report)
    sources = PreparationReport.read_sources(
        read(path)["report"],
        source_bundle=read(session.directory / read(path)["source_package_path"]),
    )
    assert {item.path for item in sources} == {"assembly.py", "turn.txt"}
    assert next(item for item in sources if item.path == "turn.txt").source_bytes() == raw
