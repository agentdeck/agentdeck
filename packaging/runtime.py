#!/usr/bin/env python3
"""Build-only portable runtime tooling (SPEC-RUNTIME). Requires Python >=3.11.

Normal build consumes committed per-target locks. `lock` is an explicit network
resolution step. No part of this module runs during end-user setup.
"""

from __future__ import annotations

import argparse
import email
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "packaging"
PYTHON_LOCK = json.loads((HERE / "python-lock.json").read_text(encoding="utf-8"))
TARGETS = tuple(PYTHON_LOCK["targets"])


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run(args: list[str], **kwargs) -> None:
    print("+", " ".join(map(str, args)), flush=True)
    subprocess.run(list(map(str, args)), check=True, **kwargs)


def target_platforms(target: str) -> list[str]:
    if target == "linux-x86_64-glibc":
        return [f"manylinux_2_{v}_x86_64" for v in range(28, 16, -1)] + ["manylinux2014_x86_64"]
    if target == "windows-x86_64":
        return ["win_amd64"]
    from pip._vendor.packaging.tags import mac_platforms

    return list(mac_platforms((11, 0), "arm64" if target == "macos-arm64" else "x86_64"))


def pip_target_args(target: str) -> list[str]:
    result = [
        "--only-binary=:all:",
        "--implementation",
        "cp",
        "--python-version",
        "3.11",
        "--abi",
        "cp311",
    ]
    for item in target_platforms(target):
        result.extend(["--platform", item])
    return result


def environment(target: str) -> dict[str, str]:
    from pip._vendor.packaging.markers import default_environment

    env = default_environment()
    env.update(
        python_version="3.11",
        python_full_version=PYTHON_LOCK["python_version"],
        implementation_version=PYTHON_LOCK["python_version"],
        extra="",
    )
    if target.startswith("windows"):
        env.update(
            os_name="nt", sys_platform="win32", platform_system="Windows", platform_machine="AMD64"
        )
    elif target.startswith("macos"):
        env.update(
            os_name="posix",
            sys_platform="darwin",
            platform_system="Darwin",
            platform_machine="arm64" if target.endswith("arm64") else "x86_64",
        )
    else:
        env.update(
            os_name="posix",
            sys_platform="linux",
            platform_system="Linux",
            platform_machine="x86_64",
        )
    return env


def wheel_metadata(path: Path):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.endswith(".dist-info/METADATA")]
        if len(names) != 1:
            raise ValueError(f"Expected one wheel METADATA: {path.name}")
        return email.message_from_bytes(z.read(names[0]))


def validate_closure(wheels: list[Path], target: str, roots: list[str]) -> list[str]:
    """Check target markers (pip --platform alone evaluates host markers)."""
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.utils import canonicalize_name

    metadata = {canonicalize_name(wheel_metadata(p)["Name"]): wheel_metadata(p) for p in wheels}
    needed = [Requirement(r) for r in roots]
    visited = set()
    missing = set()
    while needed:
        req = needed.pop()
        key = canonicalize_name(req.name)
        item = metadata.get(key)
        if item is None:
            missing.add(str(req))
            continue
        if item["Version"] not in req.specifier:
            raise ValueError(f"Dependency closure conflict: {req}, found {item['Version']}")
        extras = frozenset(req.extras)
        if (key, extras) in visited:
            continue
        visited.add((key, extras))
        for value in item.get_all("Requires-Dist", []):
            dep = Requirement(value)
            if dep.marker is None or any(
                dep.marker.evaluate({**environment(target), "extra": extra})
                for extra in (set(extras) | {""})
            ):
                needed.append(dep)
    return sorted(missing)


def lock_target(target: str, cache: Path) -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    roots = project["dependencies"] + project["optional-dependencies"]["providers"]
    wheelhouse = cache / "wheelhouse" / target
    wheelhouse.mkdir(parents=True, exist_ok=True)
    requirements = list(roots)
    for _ in range(5):
        # A lock refresh must not retain wheels from an older resolution.
        for previous in wheelhouse.glob("*.whl"):
            previous.unlink()
        run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--disable-pip-version-check",
                "--dest",
                str(wheelhouse),
                *pip_target_args(target),
                *requirements,
            ]
        )
        wheels = sorted(wheelhouse.glob("*.whl"))
        missing = validate_closure(wheels, target, roots)
        if not missing:
            break
        requirements.extend(missing)
    else:
        raise ValueError(f"Target dependency closure unresolved: {missing}")
    packages = []
    for path in wheels:
        meta = wheel_metadata(path)
        packages.append(
            {
                "name": meta["Name"],
                "version": meta["Version"],
                "filename": path.name,
                "sha256": sha256(path),
                "bytes": path.stat().st_size,
            }
        )
    packages.sort(key=lambda item: item["name"].lower())
    doc = {
        "schema_version": 1,
        "target": target,
        "python_version": PYTHON_LOCK["python_version"],
        "roots": roots,
        "packages": packages,
    }
    write_json(HERE / "locks" / f"{target}.json", doc)
    write_requirements(HERE / "locks" / f"{target}.txt", packages)


def requirements_text(packages: list[dict]) -> str:
    return "# Generated by packaging/runtime.py lock; do not hand edit.\n" + "".join(
        f"{p['name']}=={p['version']} --hash=sha256:{p['sha256']}\n" for p in packages
    )


def write_requirements(path: Path, packages: list[dict]) -> None:
    path.write_text(requirements_text(packages), encoding="utf-8")


def verified_download(url: str, destination: Path, expected: str) -> None:
    if destination.exists():
        if sha256(destination) != expected:
            raise ValueError(f"Cached file checksum mismatch: {destination.name}")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".partial")
    try:
        urllib.request.urlretrieve(url, partial)
        if sha256(partial) != expected:
            raise ValueError(f"Download checksum mismatch: {destination.name}")
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)


def safe_extract(archive: Path, destination: Path) -> None:
    """Validate every member/link before any writes; never invoke archive code."""
    destination = destination.resolve()
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        names = set()
        for member in members:
            path = PurePosixPath(member.name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in member.name
                or not path.parts
                or path.parts[0] != "python"
            ):
                raise ValueError(f"Unsafe Python archive path: {member.name!r}")
            if path.as_posix() in names:
                raise ValueError(f"Duplicate archive path: {member.name!r}")
            names.add(path.as_posix())
            if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
                raise ValueError(f"Unsupported archive entry: {member.name!r}")
            if member.issym() or member.islnk():
                if "\\" in member.linkname or PurePosixPath(member.linkname).is_absolute():
                    raise ValueError(f"Unsafe Python archive link: {member.name!r}")
                base = destination / path.parent if member.issym() else destination
                resolved = (base / member.linkname).resolve()
                if not resolved.is_relative_to(destination / "python"):
                    raise ValueError(f"Escaping Python archive link: {member.name!r}")
        # Validate parent types before extraction, regardless of archive order.
        # tarfile otherwise writes the earlier members before discovering a
        # file/directory conflict, leaving a partly extracted malformed tree.
        kinds = {PurePosixPath(m.name): m for m in members}
        for member in members:
            for parent in PurePosixPath(member.name).parents:
                if parent in kinds and kinds[parent].isfile():
                    raise ValueError(f"Archive file/directory conflict: {member.name!r}")
        # Reject any member nested below a link, including forward references.
        links = {PurePosixPath(m.name) for m in members if m.issym() or m.islnk()}
        for member in members:
            if any(parent in links for parent in PurePosixPath(member.name).parents):
                raise ValueError(f"Archive writes through a link: {member.name!r}")
        tar.extractall(destination, members=members, filter="data")


def native_target() -> str:
    machine = platform.machine().lower()
    if sys.platform == "win32" and machine in {"amd64", "x86_64"}:
        return "windows-x86_64"
    if sys.platform == "darwin" and machine in {"arm64", "aarch64"}:
        return "macos-arm64"
    if sys.platform == "darwin" and machine == "x86_64":
        raise ValueError("Intel macOS portable runtimes are not supported")
    if sys.platform.startswith("linux") and machine == "x86_64":
        return "linux-x86_64-glibc"
    raise ValueError(f"Unsupported native platform: {sys.platform}/{machine}")


def site_packages(root: Path, target: str) -> Path:
    return (
        root
        / "python"
        / ("Lib/site-packages" if target.startswith("windows") else "lib/python3.11/site-packages")
    )


def interpreter(root: Path, target: str) -> Path:
    return root / "python" / ("python.exe" if target.startswith("windows") else "bin/python3")


def install_wheels(root: Path, target: str, wheel: Path, cache: Path) -> dict:
    lock_path = HERE / "locks" / f"{target}.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if (HERE / "locks" / f"{target}.txt").read_text(encoding="utf-8") != requirements_text(
        lock["packages"]
    ):
        raise ValueError(f"Generated requirements drifted from JSON lock: {target}")
    wheelhouse = cache / "wheelhouse" / target
    wheelhouse.mkdir(parents=True, exist_ok=True)
    # Download only already-locked, hash-required wheels; this phase may use the network.
    if any(not (wheelhouse / p["filename"]).exists() for p in lock["packages"]):
        run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--disable-pip-version-check",
                "--require-hashes",
                "--no-deps",
                "-r",
                str(HERE / "locks" / f"{target}.txt"),
                "--dest",
                str(wheelhouse),
                *pip_target_args(target),
            ]
        )
    paths = []
    for package in lock["packages"]:
        path = wheelhouse / package["filename"]
        if not path.is_file() or sha256(path) != package["sha256"]:
            raise ValueError(f"Locked wheel missing or hash mismatch: {path.name}")
        paths.append(path)
    missing = validate_closure(paths, target, lock["roots"])
    if missing:
        raise ValueError(f"Incomplete target lock: {missing}")
    # Separate offline install phase; no resolver/downloads and no executable build hooks.
    dest = site_packages(root, target)
    dest.mkdir(parents=True, exist_ok=True)
    run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-index",
            "--no-deps",
            "--no-compile",
            "--require-hashes",
            "--find-links",
            str(wheelhouse),
            "--target",
            str(dest),
            "-r",
            str(HERE / "locks" / f"{target}.txt"),
            *pip_target_args(target),
        ]
    )
    shutil.rmtree(dest / "bin", ignore_errors=True)
    run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-index",
            "--no-deps",
            "--no-compile",
            "--target",
            str(dest),
            str(wheel),
            *pip_target_args(target),
        ]
    )
    # Host-generated console scripts are not portable. The stable launchers use -m.
    shutil.rmtree(dest / "bin", ignore_errors=True)
    return lock


def omit_build_frontends(root: Path, target: str) -> None:
    """Retain complete stdlib; normal runtime never installs dependencies."""
    site = site_packages(root, target)
    for pattern in (
        "pip",
        "pip-*.dist-info",
        "setuptools",
        "setuptools-*.dist-info",
        "pkg_resources",
        "_distutils_hack",
        "distutils-precedence.pth",
    ):
        for path in site.glob(pattern):
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
    scripts = root / "python" / ("Scripts" if target.startswith("windows") else "bin")
    for path in scripts.glob("pip*"):
        if path.is_file():
            path.unlink()


def make_launchers(root: Path, target: str) -> None:
    names = ["agentdeck.ps1", "launcher.py"] if target.startswith("windows") else ["agentdeck"]
    for name in names:
        shutil.copyfile(HERE / "templates" / name, root / name)
        (root / name).chmod(0o755)


def installed_metadata(site: Path):
    return sorted(site.glob("*.dist-info/METADATA"))


def license_and_sbom(
    root: Path, target: str, lock: dict, version: str, *, wheel_sha256: str
) -> None:
    licenses = root / "LICENSES"
    licenses.mkdir()
    shutil.copyfile(ROOT / "LICENSE", licenses / "AgentDeck-MIT.txt")
    upstream = licenses / "Python-build-standalone"
    upstream.mkdir()
    for notice in PYTHON_LOCK["license_sources"]:
        source = HERE / "upstream-licenses" / notice["filename"]
        if sha256(source) != notice["sha256"]:
            raise ValueError(f"Upstream license checksum mismatch: {source.name}")
        shutil.copyfile(source, upstream / source.name)
    write_json(upstream / "provenance.json", PYTHON_LOCK["license_sources"])
    components = [
        {
            "type": "application",
            "name": "CPython",
            "version": PYTHON_LOCK["python_version"],
            "bom-ref": "cpython",
            "hashes": [{"alg": "SHA-256", "content": PYTHON_LOCK["targets"][target]["sha256"]}],
            "externalReferences": [
                {"type": "distribution", "url": PYTHON_LOCK["targets"][target]["url"]}
            ],
        }
    ]
    python_notices = [
        p
        for p in (root / "python").rglob("*")
        if p.is_file()
        and "site-packages" not in p.parts
        and ("license" in p.name.lower() or p.name.lower().startswith("copying"))
    ]
    if not python_notices:
        raise ValueError("Python distribution contains no license notices")
    for i, path in enumerate(python_notices):
        shutil.copyfile(
            path, licenses / f"CPython-{i}-{re.sub(r'[^a-zA-Z0-9_.-]', '_', path.name)}"
        )
    by_name = {p["name"].lower().replace("_", "-"): p for p in lock["packages"]}
    for path in installed_metadata(site_packages(root, target)):
        metadata = email.message_from_bytes(path.read_bytes())
        name, package_version = metadata["Name"], metadata["Version"]
        component = {
            "type": "library",
            "name": name,
            "version": package_version,
            "bom-ref": f"pkg:pypi/{name.lower()}@{package_version}",
            "purl": f"pkg:pypi/{name.lower()}@{package_version}",
        }
        license_text = metadata.get("License-Expression") or metadata.get("License")
        if license_text:
            component["licenses"] = [{"license": {"name": str(license_text)}}]
        package = by_name.get(name.lower().replace("_", "-"))
        if package:
            component["hashes"] = [{"alg": "SHA-256", "content": package["sha256"]}]
        elif name.lower().replace("_", "-") == "agentdeck-ai":
            component["hashes"] = [{"alg": "SHA-256", "content": wheel_sha256}]
        components.append(component)
        notice_paths = [
            p
            for p in path.parent.rglob("*")
            if p.is_file()
            and (
                "license" in p.name.lower()
                or p.name.lower().startswith(("copying", "notice", "authors"))
            )
        ]
        if not notice_paths and name.lower() not in {"agentdeck-ai"}:
            raise ValueError(f"No bundled license notice for {name}")
        for i, notice in enumerate(notice_paths):
            label = re.sub(r"[^a-zA-Z0-9_.-]", "_", f"{name}-{i}-{notice.name}")
            shutil.copyfile(notice, licenses / label)
    write_json(
        root / "sbom.cdx.json",
        {
            "bomFormat": "CycloneDX",
            "specVersion": "1.5",
            "version": 1,
            "metadata": {
                "properties": [
                    {
                        "name": "agentdeck:sbom-scope",
                        "value": "CPython distribution and installed Python distributions; CPython native build dependencies follow upstream provenance and license collection",
                    }
                ],
                "component": {
                    "type": "application",
                    "name": "agentdeck-runtime",
                    "version": version,
                },
            },
            "components": components,
        },
    )


def inventory(root: Path) -> dict:
    sizes = {
        "python": 0,
        "agentdeck_and_specs": 0,
        "providers_and_dependencies": 0,
        "metadata_and_licenses": 0,
    }
    count = 0
    for path in root.rglob("*"):
        if path.is_file():
            count += 1
            rel = path.relative_to(root)
            if "site-packages" in rel.parts:
                index = rel.parts.index("site-packages")
                name = rel.parts[index + 1]
                kind = (
                    "agentdeck_and_specs"
                    if name == "agentdeck" or name.startswith("agentdeck_ai-")
                    else "providers_and_dependencies"
                )
            else:
                kind = "python" if rel.parts[0] == "python" else "metadata_and_licenses"
            sizes[kind] += path.stat().st_size
    return {"extracted_bytes": sum(sizes.values()), "file_count": count, "components_bytes": sizes}


def safe_archive_names(root: Path) -> None:
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if (
            not name.isascii()
            or re.search(r"[\s\\\x00-\x1f\x7f]", name)
            or ".." in PurePosixPath(name).parts
        ):
            raise ValueError(f"Unsafe final archive name: {name!r}")
        if path.is_symlink() and not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"Escaping final archive link: {name}")
        if not (path.is_file() or path.is_dir()):
            raise ValueError(f"Non-regular final archive entry: {name}")


def pack(root: Path, output: Path, target: str) -> None:
    safe_archive_names(root)
    temporary = output.with_name(output.name + ".partial")
    if target.startswith("windows"):
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    z.write(path, path.relative_to(root).as_posix())
    else:
        with tarfile.open(temporary, "w:gz", compresslevel=9, dereference=True) as tar:
            for path in sorted(root.iterdir()):
                tar.add(path, arcname=path.name)
    temporary.replace(output)


def smoke(root: Path, target: str) -> None:
    python = interpreter(root, target)
    run(
        [
            str(python),
            "-E",
            "-s",
            "-c",
            "import agentdeck, ssl, sqlite3, ctypes, multiprocessing, importlib.resources, openai, anthropic, google.genai, ollama, typesafe_sdk; import _cffi_backend, yaml._yaml, cryptography.hazmat.bindings._rust, pydantic_core._pydantic_core, jiter, websockets.speedups, charset_normalizer.md; print('RUNTIME_IMPORTS_OK', agentdeck.__version__)",
        ]
    )
    run([str(python), "-E", "-s", "-m", "agentdeck", "doctor", "--json"])


def smoke_windows_interop(root: Path) -> None:
    # WSL binfmt launches a real Windows process. Avoid PowerShell native-command
    # async/capture differences: require both an execution marker and doctor JSON.
    python = interpreter(root, "windows-x86_64")
    python.chmod(0o755)  # WSL interop needs POSIX execute mode on ext4 staging.
    code = "import sys, agentdeck, ssl, sqlite3, ctypes, multiprocessing, importlib.resources, openai, anthropic, google.genai, ollama, typesafe_sdk; import _cffi_backend, yaml._yaml, cryptography.hazmat.bindings._rust, pydantic_core._pydantic_core, jiter, websockets.speedups, charset_normalizer.md; assert sys.platform == 'win32'; print('RUNTIME_IMPORTS_OK', agentdeck.__version__)"
    result = subprocess.run(
        [str(python), "-X", "utf8", "-B", "-E", "-s", "-c", code],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if "RUNTIME_IMPORTS_OK" not in result.stdout:
        raise ValueError("Native Windows interpreter produced no execution marker")
    print(result.stdout, flush=True)
    result = subprocess.run(
        [str(python), "-X", "utf8", "-B", "-E", "-s", "-m", "agentdeck", "doctor", "--json"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    doctor = json.loads(result.stdout)
    if not doctor.get("ok") or doctor["data"]["platform"] != "win32":
        raise ValueError("Native Windows doctor did not verify the runtime")
    print(result.stdout, flush=True)


def build(args) -> None:
    start = time.monotonic()
    target = args.target
    wheel = args.wheel.resolve()
    version = wheel_metadata(wheel)["Version"]
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    cache = args.cache.resolve()
    info = PYTHON_LOCK["targets"][target]
    python_archive = cache / "downloads" / info["filename"]
    verified_download(info["url"], python_archive, info["sha256"])
    work_parent = args.work_dir.resolve() if args.work_dir else output
    work = work_parent / f"runtime-{version}-{target}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    safe_extract(python_archive, work)
    omit_build_frontends(work, target)
    lock = install_wheels(work, target, wheel, cache)
    make_launchers(work, target)
    (work / "VERSION").write_text(version + "\n")
    license_and_sbom(work, target, lock, version, wheel_sha256=sha256(wheel))
    native = target == native_target()
    if native:
        smoke(work, target)
    elif args.windows_interop and target == "windows-x86_64" and shutil.which("powershell.exe"):
        smoke_windows_interop(work)
        native = True
    elif not args.allow_cross_assembly:
        raise ValueError(
            "Target requires native execution; use --allow-cross-assembly to produce explicitly unvalidated candidate"
        )
    for path in work.rglob("__pycache__"):
        shutil.rmtree(path)
    docs_index = site_packages(work, target) / "agentdeck" / "documentation-index.json"
    specs = json.loads(docs_index.read_text(encoding="utf-8"))
    manifest = {
        "schema_version": 1,
        "version": version,
        "target": target,
        "python_version": PYTHON_LOCK["python_version"],
        "python_release": PYTHON_LOCK["release"],
        "python_source": info,
        "dependency_lock_sha256": sha256(HERE / "locks" / f"{target}.json"),
        "wheel_sha256": sha256(wheel),
        "source_commit": specs.get("source_commit"),
        "source_dirty": specs.get("source_dirty"),
        "specs_manifest_sha256": specs["manifest_sha256"],
        "native_validation": "imports-and-doctor-passed" if native else "NOT_RUN-cross-assembled",
        "signing": "unsigned-release-candidate",
        "omitted_build_tools": ["preinstalled pip", "preinstalled setuptools"],
        "compatibility_floor": {
            "linux-x86_64-glibc": "glibc 2.28, x86-64",
            "windows-x86_64": "Windows 10 x64",
            "macos-arm64": "macOS 11 arm64",
        }[target],
        **inventory(work),
    }
    write_json(work / "runtime-manifest.json", manifest)
    extension = ".zip" if target.startswith("windows") else ".tar.gz"
    archive = output / f"agentdeck-runtime-{version}-{target}{extension}"
    pack(work, archive, target)
    result = {
        "schema_version": 1,
        "version": version,
        "target": target,
        "filename": archive.name,
        "url": f"https://github.com/agentdeck/agentdeck/releases/download/v{version}/{archive.name}",
        "sha256": sha256(archive),
        "compressed_bytes": archive.stat().st_size,
        "launcher": "agentdeck.ps1" if target.startswith("windows") else "agentdeck",
        "native_validation": manifest["native_validation"],
        "build_seconds": round(time.monotonic() - start, 3),
        **inventory(work),
    }
    write_json(output / f"{target}.manifest.json", result)
    print(json.dumps(result, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    lock = commands.add_parser(
        "lock", help="Deliberately resolve and pin platform wheels (network required)"
    )
    lock.add_argument("--target", choices=TARGETS, required=True)
    lock.add_argument("--cache", type=Path, default=ROOT / ".cache" / "runtime")
    builder = commands.add_parser("build", help="Build from pinned input; install offline")
    builder.add_argument("--target", choices=TARGETS, required=True)
    builder.add_argument("--wheel", type=Path, required=True)
    builder.add_argument("--cache", type=Path, default=ROOT / ".cache" / "runtime")
    builder.add_argument("--output", type=Path, default=ROOT / "dist" / "runtime")
    builder.add_argument(
        "--work-dir",
        type=Path,
        help="Case-sensitive staging filesystem (use Linux /tmp when output is on WSL DrvFS)",
    )
    builder.add_argument("--allow-cross-assembly", action="store_true")
    builder.add_argument(
        "--windows-interop",
        action="store_true",
        help="Validate Windows native CPython through WSL interop",
    )
    args = parser.parse_args()
    if args.command == "lock":
        lock_target(args.target, args.cache)
    else:
        build(args)


if __name__ == "__main__":
    main()
