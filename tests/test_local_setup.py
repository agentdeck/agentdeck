"""Process-level bootstrap invariants; fake interpreter isolates installer tests.

These tests do not claim a real CPython/Game smoke. The release acceptance run
uses the actual runtime archive and the same bootstrap with a native-only PATH.
"""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "packaging" / "bootstrap" / "setup.sh"
VERSION = "0.5.0rc4"
TARGET = "linux-x86_64-glibc"


@pytest.fixture
def native_env(tmp_path):
    """A PATH that genuinely has no Python, pip, Node, npm, or uv executable."""
    if sys.platform != "linux":
        pytest.skip("These POSIX process tests use Linux; native Windows has release smoke tests")
    native = tmp_path / "native-tools"
    native.mkdir()
    for tool in (
        "sh",
        "dirname",
        "uname",
        "cat",
        "awk",
        "tar",
        "gzip",
        "mkdir",
        "mv",
        "rm",
        "rmdir",
        "sleep",
        "mktemp",
        "chmod",
        "tr",
        "wc",
        "cp",
        "sha256sum",
        "getconf",
    ):
        resolved = shutil.which(tool)
        if resolved is None:
            pytest.skip(f"Native bootstrap test needs {tool}")
        (native / tool).symlink_to(resolved)
    env = os.environ.copy()
    env["PATH"] = str(native)
    env.pop("AGENTDECK_HOME", None)
    env.pop("TAR_OPTIONS", None)
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        env.pop(key, None)
    return env


def archive_for(tmp_path, version=VERSION, extra=None, invalid=False):
    filename = tmp_path / f"runtime-{version}-{time.time_ns()}.tar.gz"
    files = {
        "VERSION": (version + "\n").encode(),
        "runtime-manifest.json": b"{}\n",
        "agentdeck": b"#!/bin/sh\nexit 0\n",
        # Deliberate installer fixture, not a fake result from the product demo.
        "python/bin/python3": b"#!/bin/sh\nexit " + (b"1" if invalid else b"0") + b"\n",
    }
    with tarfile.open(filename, "w:gz") as archive:
        for name, data in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            item.mode = 0o755 if name in ("agentdeck", "python/bin/python3") else 0o644
            archive.addfile(item, io.BytesIO(data))
        if extra:
            extra(archive)
    return filename


def pins_for(tmp_path, archive, version=VERSION, digest=None):
    pins = tmp_path / f"pins-{time.time_ns()}.tsv"
    digest = digest or hashlib.sha256(archive.read_bytes()).hexdigest()
    pins.write_text(
        f"{version}\t{TARGET}\thttps://github.com/agentdeck/agentdeck/releases/download/v{version}/{archive.name}\t{digest}\t{archive.name}\n",
        encoding="utf-8",
    )
    return pins


def command(data_dir, pins, archive=None, version=VERSION):
    args = [
        "sh",
        str(SETUP),
        "--version",
        version,
        "--data-dir",
        str(data_dir),
        "--pins",
        str(pins),
    ]
    if archive:
        args.extend(["--archive", str(archive)])
    return args


def run_setup(args, env):
    return subprocess.run(args, env=env, capture_output=True, text=True, timeout=20)


def test_ls1_native_only_install_paths_and_reuse(tmp_path, native_env):
    """LS1/LS6: no global interpreter, literal shell-sensitive user paths, no redownload."""
    archive = archive_for(tmp_path)
    pins = pins_for(tmp_path, archive)
    data_dir = tmp_path / "usuário com espaços ; $(touch INJECTED) ' quoted"
    result = run_setup(command(data_dir, pins, archive), native_env)
    assert result.returncode == 0, result.stderr
    launcher = Path(result.stdout.strip())
    assert launcher.is_file()
    assert not (tmp_path / "INJECTED").exists()
    archive.unlink()
    # There is no downloader in PATH; only reuse can succeed.
    second = run_setup(command(data_dir, pins), native_env)
    assert second.returncode == 0, second.stderr
    assert second.stdout == result.stdout
    assert (data_dir / "current-runtime.txt").read_text().strip() == str(launcher.parent)


def test_ls2_bad_hash_never_activates(tmp_path, native_env):
    archive = archive_for(tmp_path)
    pins = pins_for(tmp_path, archive, digest="0" * 64)
    data_dir = tmp_path / "data"
    result = run_setup(command(data_dir, pins, archive), native_env)
    assert result.returncode != 0 and "checksum mismatch" in result.stderr
    assert not (data_dir / "current-runtime.txt").exists()
    assert not (data_dir / "runtimes" / VERSION / TARGET).exists()


@pytest.mark.parametrize(
    "member",
    [
        "../escape",
        "/absolute",
        "dir/../../escape",
        "C:/escape",
        "dir\\escape",
        "dir//escape",
        "./escape",
    ],
)
def test_ls3_traversal_rejected_before_execution(tmp_path, native_env, member):
    def extra(archive):
        item = tarfile.TarInfo(member)
        item.size = 1
        archive.addfile(item, io.BytesIO(b"x"))

    archive = archive_for(tmp_path, extra=extra)
    data_dir = tmp_path / "data"
    result = run_setup(command(data_dir, pins_for(tmp_path, archive), archive), native_env)
    assert result.returncode != 0 and "Unsafe archive" in result.stderr
    assert not (data_dir / "current-runtime.txt").exists()
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE])
def test_ls3_links_and_special_members_rejected(tmp_path, native_env, kind):
    def extra(archive):
        item = tarfile.TarInfo("link")
        item.type = kind
        item.linkname = "../../outside"
        archive.addfile(item)

    archive = archive_for(tmp_path, extra=extra)
    result = run_setup(command(tmp_path / "data", pins_for(tmp_path, archive), archive), native_env)
    assert result.returncode != 0 and "Unsafe archive member type" in result.stderr


def test_ls3_duplicate_rejected(tmp_path, native_env):
    def extra(archive):
        item = tarfile.TarInfo("VERSION")
        item.size = 1
        archive.addfile(item, io.BytesIO(b"x"))

    archive = archive_for(tmp_path, extra=extra)
    result = run_setup(command(tmp_path / "data", pins_for(tmp_path, archive), archive), native_env)
    assert result.returncode != 0 and "duplicate" in result.stderr


def test_ls3_file_directory_conflict_rejected(tmp_path, native_env):
    def extra(archive):
        for name in ("conflict", "conflict/child"):
            item = tarfile.TarInfo(name)
            item.size = 1
            archive.addfile(item, io.BytesIO(b"x"))

    archive = archive_for(tmp_path, extra=extra)
    result = run_setup(command(tmp_path / "data", pins_for(tmp_path, archive), archive), native_env)
    assert result.returncode != 0 and "file/directory conflict" in result.stderr


def test_ls4_failed_upgrade_preserves_current_and_records(tmp_path, native_env):
    data_dir = tmp_path / "data"
    archive = archive_for(tmp_path)
    installed = run_setup(command(data_dir, pins_for(tmp_path, archive), archive), native_env)
    assert installed.returncode == 0, installed.stderr
    record = data_dir / "user-record.json"
    record.write_text('{"immutable": true}')
    old_pointer = (data_dir / "current-runtime.txt").read_bytes()
    bad = archive_for(tmp_path, version="0.6.0", invalid=True)
    failed = run_setup(
        command(data_dir, pins_for(tmp_path, bad, "0.6.0"), bad, "0.6.0"), native_env
    )
    assert failed.returncode != 0 and "validation failed" in failed.stderr
    assert (data_dir / "current-runtime.txt").read_bytes() == old_pointer
    assert record.read_text() == '{"immutable": true}'
    assert Path(installed.stdout.strip()).exists()


def test_ls5_two_sessions_activate_one_consistent_runtime(tmp_path, native_env):
    archive = archive_for(tmp_path)
    data_dir = tmp_path / "data"
    args = command(data_dir, pins_for(tmp_path, archive), archive)
    processes = [
        subprocess.Popen(
            args, env=native_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        for _ in range(2)
    ]
    outputs = [process.communicate(timeout=20) for process in processes]
    assert all(process.returncode == 0 for process in processes), outputs
    assert outputs[0][0] == outputs[1][0]
    assert not list((data_dir / "runtimes" / VERSION).glob(".prepare-*"))
    assert not list((data_dir / "locks").iterdir())


def test_ls2_network_failure_no_false_install(tmp_path, native_env):
    archive = archive_for(tmp_path)
    native = Path(native_env["PATH"])
    curl = native / "curl"
    curl.write_text("#!/bin/sh\nexit 7\n")
    curl.chmod(0o755)
    data_dir = tmp_path / "data"
    result = run_setup(command(data_dir, pins_for(tmp_path, archive)), native_env)
    assert result.returncode != 0 and "download failed" in result.stderr
    assert not (data_dir / "current-runtime.txt").exists()


def test_ls7_replace_bootstrap_preserves_data(tmp_path, native_env):
    cache = tmp_path / "bootstrap-copy"
    shutil.copytree(ROOT / "packaging" / "bootstrap", cache)
    archive = archive_for(tmp_path)
    pins = pins_for(tmp_path, archive)
    data_dir = tmp_path / "persistent"
    args = command(data_dir, pins, archive)
    args[1] = str(cache / "setup.sh")
    result = run_setup(args, native_env)
    assert result.returncode == 0, result.stderr
    shutil.rmtree(cache)
    shutil.copytree(ROOT / "packaging" / "bootstrap", cache)
    archive.unlink()
    args = command(data_dir, pins)
    args[1] = str(cache / "setup.sh")
    reused = run_setup(args, native_env)
    assert reused.returncode == 0 and reused.stdout == result.stdout


def test_wsl_uses_process_linux_target(native_env):
    result = run_setup(["sh", str(SETUP), "--print-target"], native_env)
    assert result.returncode == 0 and result.stdout.strip() == TARGET


@pytest.mark.parametrize("reply", ["glibc 2.27", "musl 1.2.5"])
def test_unsupported_libc_rejected(native_env, reply):
    tool = Path(native_env["PATH"]) / "getconf"
    tool.unlink()
    tool.write_text(f"#!/bin/sh\nprintf '%s\\n' '{reply}'\n")
    tool.chmod(0o755)
    result = run_setup(["sh", str(SETUP), "--print-target"], native_env)
    assert result.returncode != 0 and "glibc 2.28" in result.stderr


def test_nonofficial_pin_rejected(tmp_path, native_env):
    archive = archive_for(tmp_path)
    pins = pins_for(tmp_path, archive)
    pins.write_text(
        pins.read_text().replace(
            "https://github.com/agentdeck/agentdeck/releases/download/",
            "https://untrusted.invalid/",
        )
    )
    result = run_setup(command(tmp_path / "data", pins, archive), native_env)
    assert result.returncode != 0 and "official AgentDeck" in result.stderr
