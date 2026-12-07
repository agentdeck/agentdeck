"""Adversarial distribution validation; fixtures never download or call providers."""

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

import pytest

if sys.version_info < (3, 11):
    pytest.skip("The distribution build tool requires Python 3.11", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("audit_runtime", ROOT / "packaging/runtime.py")
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)


@pytest.mark.parametrize("reverse", [False, True])
def test_rt5_python_archive_file_parent_conflict_fails_before_writes(tmp_path, reverse):
    archive = tmp_path / "conflict.tar.gz"
    names = ["python/package", "python/package/module.py"]
    if reverse:
        names.reverse()
    with tarfile.open(archive, "w:gz") as tar:
        for name in names:
            entry = tarfile.TarInfo(name)
            entry.size = 1
            tar.addfile(entry, io.BytesIO(b"x"))
    destination = tmp_path / "extracted"
    destination.mkdir()
    with pytest.raises(ValueError, match="conflict"):
        runtime.safe_extract(archive, destination)
    assert list(destination.iterdir()) == []


def test_runtime_unknown_macos_architecture_is_not_claimed_as_x86(monkeypatch):
    monkeypatch.setattr(runtime.sys, "platform", "darwin")
    monkeypatch.setattr(runtime.platform, "machine", lambda: "unsupported-fixture")
    with pytest.raises(ValueError, match="Unsupported native platform"):
        runtime.native_target()


def _bootstrap_fixture(tmp_path, *, report):
    """A private executable fixture exercises setup logic, not CPython portability."""
    version = "0.0.0audit"
    tree = tmp_path / "fixture"
    python = tree / "python/bin/python3"
    python.parent.mkdir(parents=True)
    # Global Python is intentionally used only by this inert private interpreter double.
    python.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f"  *'-m agentdeck doctor --json'*) printf '%s\\n' '{json.dumps(report)}'; exit 0;;\n"
        "  *'import agentdeck, yaml, openai, anthropic'*) exit 0;;\n"
        "esac\n"
        f'exec "{sys.executable}" "$@"\n'
    )
    python.chmod(0o755)
    (tree / "agentdeck").write_text("#!/bin/sh\nexit 0\n")
    (tree / "agentdeck").chmod(0o755)
    (tree / "VERSION").write_text(version + "\n")
    (tree / "runtime-manifest.json").write_text("{}")
    archive = tmp_path / "runtime.tar.gz"
    target = runtime.native_target()
    runtime.pack(tree, archive, target)
    pins = tmp_path / "pins.tsv"
    pins.write_text(
        f"{version}\t{target}\thttps://github.com/agentdeck/agentdeck/releases/download/v{version}/{archive.name}\t{runtime.sha256(archive)}\t{archive.name}\n"
    )
    data = tmp_path / "Data São Paulo & literal"
    data.mkdir()
    (data / "current-runtime.txt").write_text("prior-runtime\n")
    return archive, pins, data, version


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bootstrap process fixture")
@pytest.mark.parametrize(
    "report",
    [
        {"ok": True, "data": {"agentdeck_version": "wrong", "documentation": {"ok": True}}},
        {"ok": False, "data": {"agentdeck_version": "0.0.0audit", "documentation": {"ok": True}}},
        {"ok": True, "data": {"agentdeck_version": "0.0.0audit", "documentation": {"ok": False}}},
    ],
)
def test_ls4_ls13_posix_setup_rejects_invalid_doctor_facts(tmp_path, report):
    archive, pins, data, version = _bootstrap_fixture(tmp_path, report=report)
    result = subprocess.run(
        [
            "sh",
            str(ROOT / "packaging/bootstrap/setup.sh"),
            "--version",
            version,
            "--pins",
            str(pins),
            "--archive",
            str(archive),
            "--data-dir",
            str(data),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert "validation failed" in result.stderr
    assert (data / "current-runtime.txt").read_text(encoding="utf-8") == "prior-runtime\n"
    assert not (data / "runtimes" / version / runtime.native_target()).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bootstrap process fixture")
def test_ls1_ls6_setup_reuses_valid_receipt_without_archive_or_global_runtime(tmp_path):
    report = {
        "ok": True,
        "data": {"agentdeck_version": "0.0.0audit", "documentation": {"ok": True}},
    }
    archive, pins, data, version = _bootstrap_fixture(tmp_path, report=report)
    native = tmp_path / "native"
    native.mkdir()
    for name in (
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
        "getconf",
        "sha256sum",
        "shasum",
    ):
        resolved = shutil.which(name)
        if resolved:
            (native / name).symlink_to(resolved)
    environment = {**os.environ, "PATH": str(native)}
    assert all(
        shutil.which(name, path=str(native)) is None
        for name in ("python", "python3", "node", "pip", "git", "curl", "wget")
    )
    base = [
        str(native / "sh"),
        str(ROOT / "packaging/bootstrap/setup.sh"),
        "--version",
        version,
        "--pins",
        str(pins),
        "--data-dir",
        str(data),
    ]
    first = subprocess.run(
        base + ["--archive", str(archive)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert first.returncode == 0, first.stderr
    archive.unlink()
    second = subprocess.run(base, env=environment, capture_output=True, text=True, timeout=15)
    assert second.returncode == 0, second.stderr
    assert first.stdout == second.stdout
    assert (data / "current-runtime.txt").read_text(encoding="utf-8").strip() == str(
        Path(first.stdout.strip()).parent
    )
    assert sorted(path.name for path in data.iterdir()) == [
        "current-runtime.txt",
        "locks",
        "runtimes",
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bootstrap process fixture")
@pytest.mark.parametrize(
    "malformation",
    [
        "traversal",
        "absolute",
        "duplicate",
        "link",
        "special",
        "file_parent",
        "dot",
        "control",
        "checksum",
    ],
)
def test_ls2_ls3_hostile_archive_preserves_previous_installation(tmp_path, malformation):
    report = {
        "ok": True,
        "data": {"agentdeck_version": "0.0.0audit", "documentation": {"ok": True}},
    }
    archive, pins, data, version = _bootstrap_fixture(tmp_path, report=report)
    with tarfile.open(archive, "w:gz") as tar:
        names = {
            "traversal": ["../outside"],
            "absolute": [str(tmp_path / "outside")],
            "duplicate": ["same", "same"],
            "link": ["linked"],
            "special": ["pipe"],
            "file_parent": ["file", "file/child"],
            "dot": ["./file"],
            "control": ["file\ncontrol"],
            "checksum": ["ordinary"],
        }[malformation]
        for name in names:
            entry = tarfile.TarInfo(name)
            if malformation == "link":
                entry.type, entry.linkname = tarfile.SYMTYPE, str(tmp_path / "outside")
            elif malformation == "special":
                entry.type = tarfile.FIFOTYPE
            tar.addfile(entry)
    if malformation != "checksum":
        fields = pins.read_text(encoding="utf-8").strip().split("\t")
        fields[3] = runtime.sha256(archive)
        pins.write_text("\t".join(fields) + "\n")
    result = subprocess.run(
        [
            "sh",
            str(ROOT / "packaging/bootstrap/setup.sh"),
            "--version",
            version,
            "--pins",
            str(pins),
            "--archive",
            str(archive),
            "--data-dir",
            str(data),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert (data / "current-runtime.txt").read_text(encoding="utf-8") == "prior-runtime\n"
    assert not (tmp_path / "outside").exists()
    assert list((data / "runtimes" / version).iterdir()) == []


def test_rt3_sbom_includes_agentdeck_wheel_hash(tmp_path):
    root = tmp_path / "runtime"
    metadata = (
        runtime.site_packages(root, "linux-x86_64-glibc") / "agentdeck_ai-0.0.0.dist-info/METADATA"
    )
    metadata.parent.mkdir(parents=True)
    metadata.write_text("Name: agentdeck-ai\nVersion: 0.0.0\nLicense: MIT\n")
    (root / "python/LICENSE").write_text("Python fixture license")
    digest = "a" * 64
    runtime.license_and_sbom(
        root, "linux-x86_64-glibc", {"packages": []}, "0.0.0", wheel_sha256=digest
    )
    sbom = json.loads((root / "sbom.cdx.json").read_text(encoding="utf-8"))
    component = next(item for item in sbom["components"] if item["name"] == "agentdeck-ai")
    assert component["hashes"] == [{"alg": "SHA-256", "content": digest}]


def test_rt7_failed_pack_preserves_completed_archive(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    root.mkdir()
    (root / "VERSION").write_text("fixture\n")
    output = tmp_path / "runtime.tar.gz"
    output.write_bytes(b"completed-archive")

    def fail(*args, **kwargs):
        raise OSError("fixture disk failure")

    monkeypatch.setattr(runtime.tarfile.TarFile, "add", fail)
    with pytest.raises(OSError, match="disk failure"):
        runtime.pack(root, output, "linux-x86_64-glibc")
    assert output.read_bytes() == b"completed-archive"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bootstrap process fixture")
def test_ls5_stale_lock_times_out_without_takeover(tmp_path):
    report = {
        "ok": True,
        "data": {"agentdeck_version": "0.0.0audit", "documentation": {"ok": True}},
    }
    archive, pins, data, version = _bootstrap_fixture(tmp_path, report=report)
    lock = data / "locks" / f"{version}-{runtime.native_target()}.lock"
    lock.mkdir(parents=True)
    native = tmp_path / "fast-timer"
    native.mkdir()
    sleep = native / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o755)
    result = subprocess.run(
        [
            "sh",
            str(ROOT / "packaging/bootstrap/setup.sh"),
            "--version",
            version,
            "--pins",
            str(pins),
            "--archive",
            str(archive),
            "--data-dir",
            str(data),
        ],
        env={**os.environ, "PATH": str(native) + os.pathsep + os.environ["PATH"]},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert "lock timeout" in result.stderr.lower()
    assert lock.is_dir()
    assert (data / "current-runtime.txt").read_text(encoding="utf-8") == "prior-runtime\n"


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows bootstrap contract")
def test_windows_bootstrap_rejects_hash_mismatch_without_module_autoload(tmp_path):
    """Verification uses .NET even with no developer tools or optional modules on PATH."""
    import os
    import shutil
    import subprocess

    root = Path(__file__).resolve().parents[2]
    script = tmp_path / "setup.ps1"
    shutil.copyfile(root / "packaging/bootstrap/setup.ps1", script)
    archive = tmp_path / "agentdeck-runtime-fixture-windows-x86_64.zip"
    archive.write_bytes(b"tampered archive")
    pins = tmp_path / "pins.tsv"
    pins.write_text(
        "\t".join(
            [
                "fixture",
                "windows-x86_64",
                "https://github.com/agentdeck/agentdeck/releases/download/vfixture/" + archive.name,
                "0" * 64,
                archive.name,
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    destination = tmp_path / "runtime with espaço"
    destination.mkdir()
    pointer = destination / "current-runtime.txt"
    pointer.write_text("prior-runtime\n", encoding="utf-8")
    system = Path(os.environ["SystemRoot"]) / "System32"
    environment = dict(os.environ)
    environment["PATH"] = str(system)
    # Only the inbox module directory is relevant; no installed user module can
    # supply a hash helper and accidentally make the old implementation pass.
    environment["PSModulePath"] = str(tmp_path / "no-modules")
    result = subprocess.run(
        [
            str(system / "WindowsPowerShell/v1.0/powershell.exe"),
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(script),
            "-Version",
            "fixture",
            "-DataDir",
            str(destination),
            "-Pins",
            str(pins),
            "-Archive",
            str(archive),
        ],
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode != 0
    assert "Runtime checksum mismatch" in result.stderr
    assert pointer.read_text(encoding="utf-8") == "prior-runtime\n"
    assert not (destination / "runtimes/fixture/windows-x86_64").exists()
