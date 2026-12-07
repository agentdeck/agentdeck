"""Distribution safety and target closure contracts (SPEC-RUNTIME RT3/RT5)."""

import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
import zipfile

import pytest

if sys.version_info < (3, 11):
    pytest.skip("The distribution build tool requires Python 3.11", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("runtime_builder", ROOT / "packaging/runtime.py")
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


def archive(path, members):
    with tarfile.open(path, "w:gz") as tar:
        for name, link in members:
            info = tarfile.TarInfo(name)
            if link is not None:
                info.type = tarfile.SYMTYPE
                info.linkname = link
                tar.addfile(info)
            else:
                info.size = 4
                tar.addfile(info, io.BytesIO(b"data"))


@pytest.mark.parametrize(
    "members",
    [
        [("../escape", None)],
        [("/tmp/escape", None)],
        [("python/../escape", None)],
        [("python/link", "../../escape")],
        [("python/link", "/tmp/escape")],
        [("python/link", "safe"), ("python/link/payload", None)],
        [("python/file", None), ("python/file", None)],
    ],
)
def test_unsafe_python_archive_rejected_before_any_write(tmp_path, members):
    source = tmp_path / "bad.tar.gz"
    archive(source, members)
    destination = tmp_path / "out"
    destination.mkdir()
    with pytest.raises(ValueError):
        runtime.safe_extract(source, destination)
    assert not list(destination.iterdir())


def test_safe_relative_python_symlink_and_final_archive_dereference(tmp_path):
    source = tmp_path / "source.tar.gz"
    archive(source, [("python/bin/python3.11", None), ("python/bin/python3", "python3.11")])
    destination = tmp_path / "runtime"
    destination.mkdir()
    runtime.safe_extract(source, destination)
    output = tmp_path / "runtime.tar.gz"
    runtime.pack(destination, output, "linux-x86_64-glibc")
    with tarfile.open(output) as tar:
        members = tar.getmembers()
        assert all(m.isfile() or m.isdir() for m in members)
        assert tar.extractfile("python/bin/python3").read() == b"data"


def test_tampered_cached_python_is_rejected(tmp_path):
    path = tmp_path / "python.tar.gz"
    path.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="checksum mismatch"):
        runtime.verified_download("https://invalid.example/unused", path, "0" * 64)


def test_target_locks_are_exact_and_distinct():
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras = project["optional-dependencies"]
    for provider in ("openai", "anthropic", "google", "ollama", "typesafe"):
        for aggregate in ("providers", "dev", "all"):
            assert set(extras[provider]).issubset(extras[aggregate])
    for target in runtime.TARGETS:
        lock = json.loads((ROOT / "packaging/locks" / f"{target}.json").read_text(encoding="utf-8"))
        assert lock["roots"] == project["dependencies"] + extras["providers"]
        assert lock["target"] == target
        assert lock["python_version"] == runtime.PYTHON_LOCK["python_version"]
        assert (ROOT / "packaging/locks" / f"{target}.txt").read_text(
            encoding="utf-8"
        ) == runtime.requirements_text(lock["packages"])
        names = [p["name"].lower() for p in lock["packages"]]
        assert len(names) == len(set(names))
        assert {
            "openai",
            "anthropic",
            "google-genai",
            "ollama",
            "socksio",
            "pyyaml",
            "typesafe-sdk",
        } <= set(names)
        assert all(
            len(p["sha256"]) == 64 and p["filename"].endswith(".whl") for p in lock["packages"]
        )


def test_target_marker_closure_detects_windows_only_missing_dependency(tmp_path):
    wheel = tmp_path / "example-1-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr(
            "example-1.dist-info/METADATA",
            'Name: example\nVersion: 1\nRequires-Dist: windows-only>=1; sys_platform == "win32"\n',
        )
    assert runtime.validate_closure([wheel], "linux-x86_64-glibc", ["example==1"]) == []
    assert runtime.validate_closure([wheel], "windows-x86_64", ["example==1"]) == [
        'windows-only>=1; sys_platform == "win32"'
    ]


@pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX launcher; Windows covered by native acceptance"
)
def test_launcher_preserves_dynamic_imports_arguments_and_avoids_source_mutation(tmp_path):
    import os
    import subprocess

    runtime_root = tmp_path / "Runtime São Paulo 日本 & literal"
    (runtime_root / "python/bin").mkdir(parents=True)
    (runtime_root / "python/bin/python3").symlink_to(sys.executable)
    runtime.make_launchers(runtime_root, "linux-x86_64-glibc")
    workspace = tmp_path / "new source 日本"
    workspace.mkdir()
    (workspace / "new_module.py").write_text("VALUE = 42\n")
    script = workspace / "new game.py"
    script.write_text(
        "import new_module, json, sys; print(json.dumps([new_module.VALUE, sys.argv[1:], sys.flags.dont_write_bytecode, sys.flags.ignore_environment, sys.flags.no_user_site, sys.stdout.encoding]))\n"
    )
    args = ["spaces & literal $HOME;", "$(touch SHOULD_NOT_EXIST)"]
    result = subprocess.run(
        [str(runtime_root / "agentdeck"), "python", str(script), *args],
        cwd=workspace,
        env={**os.environ, "PYTHONHOME": "/invalid-python", "PYTHONPATH": "/invalid-site"},
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(result.stdout) == [42, args, 1, 1, 1, "utf-8"]
    assert not (workspace / "__pycache__").exists()
    assert not (workspace / "SHOULD_NOT_EXIST").exists()


def test_runtime_build_reads_utf8_provenance_on_legacy_locale(tmp_path, monkeypatch):
    from types import SimpleNamespace

    target = "windows-x86_64"
    provenance = "São Paulo 日本"
    original_read_text = Path.read_text

    def legacy_read_text(path, *args, **kwargs):
        kwargs.setdefault("encoding", "cp1252")
        return original_read_text(path, *args, **kwargs)

    def install(root, selected_target, wheel, cache):
        site = runtime.site_packages(root, selected_target) / "agentdeck"
        site.mkdir(parents=True)
        (site / "documentation-index.json").write_text(
            json.dumps(
                {"source_commit": provenance, "source_dirty": False, "manifest_sha256": "f" * 64},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return {}

    monkeypatch.setattr(Path, "read_text", legacy_read_text)
    monkeypatch.setattr(runtime, "wheel_metadata", lambda path: {"Version": "0.0.0"})
    monkeypatch.setattr(runtime, "verified_download", lambda *args: None)
    monkeypatch.setattr(runtime, "safe_extract", lambda *args: None)
    monkeypatch.setattr(runtime, "omit_build_frontends", lambda *args: None)
    monkeypatch.setattr(runtime, "install_wheels", install)
    monkeypatch.setattr(runtime, "make_launchers", lambda *args: None)
    monkeypatch.setattr(runtime, "license_and_sbom", lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime, "native_target", lambda: target)
    monkeypatch.setattr(runtime, "smoke", lambda *args: None)
    monkeypatch.setattr(
        runtime, "pack", lambda root, output, target: output.write_bytes(b"fixture")
    )
    wheel = tmp_path / "fixture.whl"
    wheel.write_bytes(b"fixture")
    runtime.build(
        SimpleNamespace(
            target=target,
            wheel=wheel,
            output=tmp_path / "output",
            cache=tmp_path / "cache",
            work_dir=None,
            windows_interop=False,
            allow_cross_assembly=False,
        )
    )
    manifest = tmp_path / "output/runtime-0.0.0-windows-x86_64/runtime-manifest.json"
    assert json.loads(manifest.read_text(encoding="utf-8"))["source_commit"] == provenance
