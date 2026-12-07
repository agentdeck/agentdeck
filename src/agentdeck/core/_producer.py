"""Observe Core provenance; installer declarations are not byte attestations."""

import hashlib
import json
import os
import re
import subprocess
from importlib import metadata
from pathlib import Path
from typing import Any


def _diagnostic(diagnostics, source, status, code, **detail):
    # Only callers' fixed labels and validated hashes enter persistent evidence.
    diagnostics.append(dict(source=source, status=status, code=code, **detail))


def _commit(value):
    return isinstance(value, str) and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value)


def _checkout(package_file, diagnostics):
    source = "git_repository"
    if len(package_file.parents) < 3:
        _diagnostic(diagnostics, source, "not_applicable", "not_source_layout")
        return None
    root = package_file.parents[2]
    # A wheel in an application's repository must not inherit that app's HEAD.
    if package_file != root / "src/agentdeck/__init__.py":
        _diagnostic(diagnostics, source, "not_applicable", "not_source_layout")
        return None
    if not (root / ".git").exists():
        _diagnostic(diagnostics, source, "unavailable", "checkout_missing")
        return None
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    def git(stage, *args):
        try:
            return subprocess.run(
                ["git", "--no-optional-locks", "-C", str(root), *args],
                capture_output=True,
                text=True,
                check=True,
                timeout=2,
                env=env,
            ).stdout.strip()
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            code = "git_error"
            if isinstance(exc, FileNotFoundError):
                code = "git_unavailable"
            elif isinstance(exc, subprocess.TimeoutExpired):
                code = "git_timeout"
            _diagnostic(diagnostics, source, "unavailable", code, stage=stage)
            return None

    top = git("root", "rev-parse", "--show-toplevel")
    if top is None:
        return None
    if Path(top).resolve() != root:
        _diagnostic(diagnostics, source, "inconsistent", "checkout_root_mismatch")
        return None
    commit = git("head_before", "rev-parse", "HEAD")
    if commit is None:
        return None
    if not _commit(commit):
        _diagnostic(diagnostics, source, "inconsistent", "invalid_commit")
        return None
    # A successful empty tree query proves absence; a failed command does not.
    member = git("package", "ls-tree", "--name-only", commit, "--", "src/agentdeck/__init__.py")
    if member is None:
        return None
    if member != "src/agentdeck/__init__.py":
        _diagnostic(diagnostics, source, "inconsistent", "package_missing_in_head")
        return None
    dirty = git("repository_status", "status", "--porcelain", "--untracked-files=normal")
    package_dirty = git(
        "package_status", "status", "--porcelain", "--untracked-files=normal", "--", "src/agentdeck"
    )
    after = git("head_after", "rev-parse", "HEAD")
    if after is None:
        return None
    if not _commit(after):
        _diagnostic(diagnostics, source, "inconsistent", "invalid_commit")
        return None
    if after != commit:
        _diagnostic(diagnostics, source, "changed", "head_changed", before=commit, after=after)
        return None
    return {
        "scope": "agentdeck_source_checkout",
        "commit_source": source,
        "commit": commit,
        "dirty": None if dirty is None else bool(dirty),
        "dirty_scope": "repository",
        "package_dirty": None if package_dirty is None else bool(package_dirty),
        "package_dirty_scope": "src/agentdeck",
    }


def _installation(package_file, version, diagnostics):
    source = "installed_direct_url"
    try:
        dist = metadata.distribution("agentdeck-ai")
    except metadata.PackageNotFoundError:
        _diagnostic(diagnostics, source, "unavailable", "distribution_missing")
        return None
    files = dist.files
    if files is None:
        _diagnostic(diagnostics, source, "unavailable", "inventory_missing")
        return None
    # Same-name distribution metadata does not establish ownership of a shadowed import.
    # Installed RECORD paths permit both separators on Windows. PackagePath is
    # POSIX-shaped, so inspect native components without rewriting POSIX literals.
    native_entries = [(item, Path(str(item))) for item in files]
    package_entries = [
        item for item, path in native_entries if path.parts[-2:] == ("agentdeck", "__init__.py")
    ]
    if not package_entries:
        _diagnostic(diagnostics, source, "unavailable", "distribution_binding_unresolved")
        return None
    if not any(Path(dist.locate_file(item)).resolve() == package_file for item in package_entries):
        _diagnostic(diagnostics, source, "inconsistent", "distribution_package_mismatch")
        return None
    if dist.version != version:
        _diagnostic(diagnostics, source, "inconsistent", "distribution_version_mismatch")
    origin_files = [
        item
        for item, path in native_entries
        if path.name == "direct_url.json" and path.parent.name.endswith(".dist-info")
    ]
    if len(origin_files) != 1:
        if not origin_files and dist.read_text("direct_url.json") is None:
            _diagnostic(diagnostics, source, "not_applicable", "direct_url_missing")
        else:
            _diagnostic(diagnostics, source, "unavailable", "direct_url_inventory_ambiguous")
        return None
    # read_text normalizes line endings; hash the installed metadata's exact bytes.
    raw = Path(dist.locate_file(origin_files[0])).read_bytes()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        _diagnostic(diagnostics, source, "inconsistent", "invalid_direct_url")
        return None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("url"), str)
        or not data["url"]
        or sum(key in data for key in ("vcs_info", "dir_info", "archive_info")) != 1
    ):
        _diagnostic(diagnostics, source, "inconsistent", "invalid_direct_url")
        return None
    if "vcs_info" not in data:
        key = "dir_info" if "dir_info" in data else "archive_info"
        if not isinstance(data[key], dict):
            _diagnostic(diagnostics, source, "inconsistent", "invalid_direct_url")
        else:
            _diagnostic(diagnostics, source, "not_applicable", "not_vcs_install")
        return None
    vcs = data["vcs_info"]
    if not isinstance(vcs, dict) or not isinstance(vcs.get("vcs"), str) or not vcs["vcs"]:
        _diagnostic(diagnostics, source, "inconsistent", "invalid_direct_url")
        return None
    if vcs["vcs"] != "git":
        _diagnostic(diagnostics, source, "unsupported", "unsupported_vcs")
        return None
    if not _commit(vcs.get("commit_id")):
        _diagnostic(diagnostics, source, "inconsistent", "invalid_commit")
        return None
    return {
        "distribution": "agentdeck-ai",
        "version": dist.version,
        "commit": vcs["commit_id"],
        "commit_source": source,
        "assurance": "installer_declared",
        "metadata_sha256": hashlib.sha256(raw).hexdigest(),
    }


def agentdeck_producer() -> dict:
    import agentdeck

    producer: dict[str, Any] = {
        "version": agentdeck.__version__,
        "source_checkout": None,
        "installation": None,
        "diagnostics": [],
    }
    diagnostics = producer["diagnostics"]
    try:
        package_file = Path(agentdeck.__file__).resolve()
    except (OSError, ValueError, TypeError, RuntimeError):
        _diagnostic(diagnostics, "imported_package", "unavailable", "package_path_unavailable")
        return {"agentdeck": producer}
    for field, source, observe in (
        ("source_checkout", "git_repository", lambda: _checkout(package_file, diagnostics)),
        (
            "installation",
            "installed_direct_url",
            lambda: _installation(package_file, producer["version"], diagnostics),
        ),
    ):
        try:
            producer[field] = observe()
        except (OSError, ValueError, TypeError, RuntimeError):
            _diagnostic(diagnostics, source, "unavailable", "observation_error")
    checkout, installation = producer["source_checkout"], producer["installation"]
    if checkout and installation and checkout["commit"] != installation["commit"]:
        _diagnostic(diagnostics, "source_comparison", "inconsistent", "commit_mismatch")
    return {"agentdeck": producer}
