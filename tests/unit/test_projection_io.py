"""Windows sharing denials preserve projection integrity and bounded failure."""

import errno
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentdeck import Recorder, SessionContext
from agentdeck.core import _durable_json as durable


@pytest.fixture
def windows_retries(monkeypatch):
    delays = []
    monkeypatch.setattr(durable, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(durable.time, "sleep", delays.append)
    return delays


@pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM])
def test_projection_read_retries_only_access_denial(tmp_path, monkeypatch, windows_retries, code):
    attempts = []

    def read_bytes(path):
        attempts.append(path)
        if len(attempts) < 3:
            raise PermissionError(code, "sharing denied")
        return b'{"revision": 7}'

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    assert durable.read_json_projection(tmp_path / "record.json") == {"revision": 7}
    assert len(attempts) == 3
    assert windows_retries == [0.005, 0.01]


def test_persistent_projection_read_denial_is_raised(tmp_path, monkeypatch, windows_retries):
    error = PermissionError(errno.EACCES, "permanent permission failure")
    attempts = []

    def denied(path):
        attempts.append(path)
        raise error

    monkeypatch.setattr(Path, "read_bytes", denied)
    with pytest.raises(PermissionError) as captured:
        durable.read_json_projection(tmp_path / "record.json")
    assert captured.value is error
    assert len(attempts) == 6
    assert sum(windows_retries) == pytest.approx(0.155)


@pytest.mark.parametrize("failure", [FileNotFoundError(), OSError(errno.EIO, "disk failed")])
def test_other_storage_failures_are_not_retried(tmp_path, monkeypatch, windows_retries, failure):
    def failed(path):
        raise failure

    monkeypatch.setattr(Path, "read_bytes", failed)
    with pytest.raises(type(failure)) as captured:
        durable.read_json_projection(tmp_path / "record.json")
    assert captured.value is failure
    assert windows_retries == []


def test_malformed_json_is_never_retried(tmp_path, monkeypatch, windows_retries):
    attempts = []

    def corrupt(path):
        attempts.append(path)
        return b'{"revision": '

    monkeypatch.setattr(Path, "read_bytes", corrupt)
    with pytest.raises(json.JSONDecodeError):
        durable.read_json_projection(tmp_path / "record.json")
    assert len(attempts) == 1
    assert windows_retries == []


def test_posix_permission_failure_is_not_retried(tmp_path, monkeypatch, windows_retries):
    monkeypatch.setattr(durable, "sys", SimpleNamespace(platform="linux"))

    def denied(path):
        raise PermissionError(errno.EACCES, "not a Windows sharing denial")

    monkeypatch.setattr(Path, "read_bytes", denied)
    with pytest.raises(PermissionError):
        durable.read_json_projection(tmp_path / "record.json")
    assert windows_retries == []


@pytest.mark.parametrize("writer", ["session", "recorder"])
@pytest.mark.parametrize("persistent", [False, True])
def test_projection_install_retries_identical_flushed_bytes_only(
    tmp_path, monkeypatch, windows_retries, writer, persistent
):
    target = tmp_path / "record.json"
    target.write_bytes(b'{"revision": 0}')
    original = durable.os.replace
    attempts = []
    error = PermissionError(errno.EACCES, "sharing denied")

    def replace(source, destination):
        attempts.append(Path(source).read_bytes())
        assert json.loads(target.read_bytes()) == {"revision": 0}
        if persistent or len(attempts) < 3:
            raise error
        original(source, destination)

    monkeypatch.setattr(durable.os, "replace", replace)
    write = lambda: (
        durable.replace_atomic(target, {"revision": 1})
        if writer == "session"
        else Recorder(output_dir=str(tmp_path))._atomic_write(str(target), {"revision": 1})
    )
    if persistent:
        with pytest.raises(PermissionError) as captured:
            write()
        assert captured.value is error
        assert len(attempts) == 6
        assert json.loads(target.read_bytes()) == {"revision": 0}
    else:
        write()
        assert len(attempts) == 3
        assert json.loads(target.read_bytes()) == {"revision": 1}
    assert all(payload == attempts[0] for payload in attempts)
    assert list(tmp_path.iterdir()) == [target]


def test_session_read_record_is_detached_disk_state_and_rejects_wrong_identity(tmp_path):
    session = SessionContext.reserve(tmp_path)
    snapshot = session.read_record()
    snapshot["preparations"].append({"path": "invented"})
    assert session.read_record()["preparations"] == []
    session.record_path.write_bytes(b'{"schema_type":"session","session_id":"another"}')
    with pytest.raises(ValueError, match="this context"):
        session.read_record()


def test_batch_inspection_uses_shared_projection_read_policy(
    tmp_path, monkeypatch, windows_retries
):
    target = tmp_path / "batch.json"
    target.write_text(
        json.dumps(
            {
                "schema_type": "batch",
                "batch_id": "batch-example",
                "metadata": {"lifecycle": {"schema_version": 1, "status": "closed"}},
            }
        ),
        encoding="utf-8",
    )
    original = Path.read_bytes
    attempts = []

    def read_bytes(path):
        attempts.append(path)
        if len(attempts) < 3:
            raise PermissionError(errno.EACCES, "sharing denied")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    assert Recorder.inspect_batch(target)["status"] == "closed"
    assert len(attempts) == 3
