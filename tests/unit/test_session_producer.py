"""Producer provenance belongs to the imported Core, not the caller's cwd."""

import hashlib
import json
import os
import subprocess
from importlib import metadata
from pathlib import Path

import pytest

import agentdeck
from agentdeck import SessionContext
from agentdeck.core._producer import agentdeck_producer


@pytest.fixture(autouse=True)
def isolate_distribution(monkeypatch):
    def missing(name):
        assert name == "agentdeck-ai"
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "distribution", missing)


def diagnostic(producer, code):
    return next(item for item in producer["diagnostics"] if item["code"] == code)


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def repo(root, relative):
    path = root / relative
    path.parent.mkdir(parents=True)
    path.write_text("# isolated producer fixture\n")
    git(root, "init", "-q")
    git(root, "add", "--", relative)
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Fixture",
    )
    return path, git(root, "rev-parse", "HEAD")


def test_core_commit_comes_from_imported_checkout_and_capture_is_frozen(tmp_path, monkeypatch):
    core_file, core_head = repo(tmp_path / "core", "src/agentdeck/__init__.py")
    _, caller_head = repo(tmp_path / "caller", "game.py")
    assert core_head != caller_head
    monkeypatch.setattr(agentdeck, "__file__", str(core_file))
    monkeypatch.setattr(agentdeck, "__version__", "fixture-version")
    monkeypatch.chdir(tmp_path / "caller")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "caller" / ".git"))

    session = SessionContext.reserve(tmp_path / "runs")
    before = (session.directory / "session.json").read_bytes()
    expected = {
        "agentdeck": {
            "version": "fixture-version",
            "source_checkout": {
                "scope": "agentdeck_source_checkout",
                "commit_source": "git_repository",
                "commit": core_head,
                "dirty": False,
                "dirty_scope": "repository",
                "package_dirty": False,
                "package_dirty_scope": "src/agentdeck",
            },
            "installation": None,
            "diagnostics": [
                {
                    "source": "installed_direct_url",
                    "status": "unavailable",
                    "code": "distribution_missing",
                }
            ],
        }
    }
    assert json.loads(before)["producer"] == expected
    assert str(tmp_path) not in json.dumps(expected)

    core_file.write_text("# modified Core\n")
    changed = agentdeck_producer()["agentdeck"]["source_checkout"]
    assert changed["dirty"] is True and changed["package_dirty"] is True
    core_file.write_text("# isolated producer fixture\n")
    (core_file.parent / "untracked.py").write_text("# new source\n")
    changed = agentdeck_producer()["agentdeck"]["source_checkout"]
    assert changed["dirty"] is True and changed["package_dirty"] is True
    (core_file.parent / "untracked.py").unlink()
    (core_file.parents[2] / "draft.md").write_text("# unrelated documentation\n")
    changed = agentdeck_producer()["agentdeck"]["source_checkout"]
    assert changed["dirty"] is True and changed["package_dirty"] is False
    monkeypatch.setattr(agentdeck, "__version__", "later-version")
    session.activate()
    session.close()
    assert (session.directory / "session.json").read_bytes() == before
    assert json.loads(session.record_path.read_bytes())["producer"] == expected


def test_wheel_under_callers_repository_does_not_inherit_its_commit(tmp_path, monkeypatch):
    repo(tmp_path / "caller", "game.py")
    wheel = tmp_path / "caller" / ".venv/lib/python3.10/site-packages/agentdeck/__init__.py"
    wheel.parent.mkdir(parents=True)
    wheel.write_text("# installed package\n")
    monkeypatch.setattr(agentdeck, "__file__", str(wheel))
    monkeypatch.chdir(tmp_path / "caller")
    producer = agentdeck_producer()["agentdeck"]
    assert producer["source_checkout"] is None
    assert diagnostic(producer, "not_source_layout")["status"] == "not_applicable"


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError("git unavailable"),
        subprocess.TimeoutExpired("git", 2),
        subprocess.CalledProcessError(128, "git"),
    ],
)
def test_git_observation_failure_does_not_prevent_session(tmp_path, monkeypatch, error):
    core_file, _ = repo(tmp_path / "core", "src/agentdeck/__init__.py")
    monkeypatch.setattr(agentdeck, "__file__", str(core_file))

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", fail)
    session = SessionContext.reserve(tmp_path / "runs")
    record = json.loads(session.record_path.read_bytes())
    producer = record["producer"]["agentdeck"]
    assert producer["version"] == agentdeck.__version__
    assert producer["source_checkout"] is None
    assert producer["diagnostics"][0]["status"] == "unavailable"
    assert "git unavailable" not in json.dumps(producer)


def test_untracked_core_layout_is_not_evidence_of_core_commit(tmp_path, monkeypatch):
    repo(tmp_path / "caller", "game.py")
    core_file = tmp_path / "caller/src/agentdeck/__init__.py"
    core_file.parent.mkdir(parents=True)
    core_file.write_text("# not part of this commit\n")
    monkeypatch.setattr(agentdeck, "__file__", str(core_file))
    producer = agentdeck_producer()["agentdeck"]
    assert producer["source_checkout"] is None
    assert diagnostic(producer, "package_missing_in_head")["status"] == "inconsistent"


@pytest.mark.parametrize("scope", ["repository_status", "package_status"])
def test_status_timeout_retains_stable_commit_and_other_observation(tmp_path, monkeypatch, scope):
    path, head = repo(tmp_path / "core", "src/agentdeck/__init__.py")
    monkeypatch.setattr(agentdeck, "__file__", str(path))
    original = subprocess.run

    def slow_status(args, **kwargs):
        if "status" in args and ("--" in args) == (scope == "package_status"):
            raise subprocess.TimeoutExpired("sensitive command must not leak", 2)
        return original(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", slow_status)
    producer = agentdeck_producer()["agentdeck"]
    checkout = producer["source_checkout"]
    assert checkout["commit"] == head
    assert checkout["dirty"] is (None if scope == "repository_status" else False)
    assert checkout["package_dirty"] is (None if scope == "package_status" else False)
    assert diagnostic(producer, "git_timeout")["stage"] == scope
    assert "sensitive" not in json.dumps(producer)


def test_verified_root_mismatch_is_distinct_from_git_unavailable(tmp_path, monkeypatch):
    path, _ = repo(tmp_path / "core", "src/agentdeck/__init__.py")
    monkeypatch.setattr(agentdeck, "__file__", str(path))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args, 0, stdout=str(tmp_path / "other-root")
        ),
    )
    producer = agentdeck_producer()["agentdeck"]
    assert producer["source_checkout"] is None
    assert diagnostic(producer, "checkout_root_mismatch")["status"] == "inconsistent"
    assert str(tmp_path) not in json.dumps(producer)


def test_changed_head_keeps_observed_hashes_without_choosing_a_stable_commit(tmp_path, monkeypatch):
    path, before = repo(tmp_path / "core", "src/agentdeck/__init__.py")
    monkeypatch.setattr(agentdeck, "__file__", str(path))
    original = subprocess.run
    heads = []
    after = "f" * 40

    def changing_head(args, **kwargs):
        result = original(args, **kwargs)
        if args[-2:] == ["rev-parse", "HEAD"]:
            heads.append(result.stdout.strip())
            if len(heads) == 2:
                result.stdout = after
        return result

    monkeypatch.setattr(subprocess, "run", changing_head)
    producer = agentdeck_producer()["agentdeck"]
    assert producer["source_checkout"] is None
    assert diagnostic(producer, "head_changed") == {
        "source": "git_repository",
        "status": "changed",
        "code": "head_changed",
        "before": before,
        "after": after,
    }


def test_failed_package_query_is_not_proof_of_package_absence(tmp_path, monkeypatch):
    path, _ = repo(tmp_path / "core", "src/agentdeck/__init__.py")
    monkeypatch.setattr(agentdeck, "__file__", str(path))
    original = subprocess.run

    def fail_tree(args, **kwargs):
        if "ls-tree" in args:
            raise subprocess.CalledProcessError(128, args, stderr="private details")
        return original(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fail_tree)
    producer = agentdeck_producer()["agentdeck"]
    assert producer["source_checkout"] is None
    assert diagnostic(producer, "git_error")["status"] == "unavailable"
    assert "private details" not in json.dumps(producer)


def installed(tmp_path, monkeypatch, raw, *, package=None, version="0.4.0", inventory=True):
    """Real dist-info inventory rather than a mocked provenance dictionary."""
    site = tmp_path / "site-packages"
    info = site / "agentdeck_ai-0.4.0.dist-info"
    info.mkdir(parents=True)
    if package is None:
        package = site / "agentdeck/__init__.py"
        package.parent.mkdir()
        package.write_text("# installed fixture\n")
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: agentdeck-ai\nVersion: {version}\n"
    )
    entries = [os.path.relpath(package, site), f"{info.name}/METADATA"]
    if raw is not None:
        (info / "direct_url.json").write_bytes(raw)
        entries.append(f"{info.name}/direct_url.json")
    if inventory:
        (info / "RECORD").write_text("".join(f"{entry},,\n" for entry in entries))
    distribution = metadata.PathDistribution(info)

    def lookup(name):
        assert name == "agentdeck-ai"
        return distribution

    monkeypatch.setattr(metadata, "distribution", lookup)
    monkeypatch.setattr(agentdeck, "__file__", str(package))
    monkeypatch.setattr(agentdeck, "__version__", "0.4.0")
    return package, info


def vcs_metadata(commit="a" * 40):
    return (
        json.dumps(
            {
                "url": "https://secret:password@private.invalid/repo.git",
                "vcs_info": {
                    "vcs": "git",
                    "commit_id": commit,
                    "requested_revision": "private-branch",
                },
            },
            indent=2,
        )
        .replace("\n", "\r\n")
        .encode()
    )


def test_installer_commit_without_git_and_exact_metadata_byte_hash(tmp_path, monkeypatch):
    raw = vcs_metadata()
    installed(tmp_path, monkeypatch, raw)

    def no_commands(*args, **kwargs):
        pytest.fail("installed provenance must work without invoking Git")

    monkeypatch.setattr(subprocess, "run", no_commands)
    session = SessionContext.reserve(tmp_path / "runs")
    identity = json.loads((session.directory / "session.json").read_bytes())
    producer = identity["producer"]["agentdeck"]
    assert producer["source_checkout"] is None
    assert producer["installation"] == {
        "distribution": "agentdeck-ai",
        "version": "0.4.0",
        "commit": "a" * 40,
        "commit_source": "installed_direct_url",
        "assurance": "installer_declared",
        "metadata_sha256": hashlib.sha256(raw).hexdigest(),
    }
    serialized = json.dumps(producer)
    for private in ("secret", "password", "private.invalid", "private-branch", str(tmp_path)):
        assert private not in serialized
    session.close()
    assert json.loads(session.record_path.read_bytes())["producer"] == identity["producer"]


@pytest.mark.parametrize("separator", ["/", "\\"])
def test_installed_record_paths_follow_native_separator_semantics(tmp_path, monkeypatch, separator):
    raw = vcs_metadata()
    _, info = installed(tmp_path, monkeypatch, raw)
    record = info / "RECORD"
    inventory = record.read_text(encoding="utf-8").replace("\\", "/")
    record.write_text(inventory.replace("/", separator), encoding="utf-8")

    producer = agentdeck_producer()["agentdeck"]
    if os.name != "nt" and separator == "\\":
        assert producer["installation"] is None
        assert diagnostic(producer, "distribution_binding_unresolved")
    else:
        assert producer["installation"]["commit"] == "a" * 40
        assert producer["installation"]["metadata_sha256"] == hashlib.sha256(raw).hexdigest()


@pytest.mark.skipif(os.name == "nt", reason="Backslash is a directory separator on Windows")
def test_posix_literal_backslash_does_not_create_package_ownership(tmp_path, monkeypatch):
    package = tmp_path / "site-packages" / "agentdeck\\__init__.py"
    package.parent.mkdir()
    package.write_text("# literal filename, not an agentdeck package\n", encoding="utf-8")
    installed(tmp_path, monkeypatch, vcs_metadata(), package=package)

    producer = agentdeck_producer()["agentdeck"]
    assert producer["installation"] is None
    assert diagnostic(producer, "distribution_binding_unresolved")


def test_installed_inventory_rejects_a_foreign_symlink_target(tmp_path, monkeypatch):
    installed(tmp_path, monkeypatch, vcs_metadata())
    foreign = tmp_path / "foreign/agentdeck/__init__.py"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("# unassociated package\n", encoding="utf-8")
    alias = tmp_path / "imported.py"
    try:
        alias.symlink_to(foreign)
    except (OSError, NotImplementedError):
        pytest.skip("Native symlink creation is unavailable")
    monkeypatch.setattr(agentdeck, "__file__", str(alias))

    producer = agentdeck_producer()["agentdeck"]
    assert producer["installation"] is None
    assert diagnostic(producer, "distribution_package_mismatch")


@pytest.mark.parametrize(
    "raw,code,status",
    [
        (None, "direct_url_missing", "not_applicable"),
        (
            b'{"url":"file:///private","dir_info":{"editable":true}}',
            "not_vcs_install",
            "not_applicable",
        ),
        (b'{"url":"file:///private","archive_info":{}}', "not_vcs_install", "not_applicable"),
        (b"not JSON", "invalid_direct_url", "inconsistent"),
        (b"\xff", "invalid_direct_url", "inconsistent"),
        (b"[]", "invalid_direct_url", "inconsistent"),
        (b'{"url":"private","vcs_info":[],"dir_info":{}}', "invalid_direct_url", "inconsistent"),
        (b'{"url":"private","vcs_info":{}}', "invalid_direct_url", "inconsistent"),
        (
            b'{"url":"private","vcs_info":{"vcs":"hg","commit_id":"123"}}',
            "unsupported_vcs",
            "unsupported",
        ),
        (vcs_metadata("main"), "invalid_commit", "inconsistent"),
        (vcs_metadata("a" * 7), "invalid_commit", "inconsistent"),
    ],
)
def test_absent_non_vcs_or_malformed_installer_metadata(tmp_path, monkeypatch, raw, code, status):
    installed(tmp_path, monkeypatch, raw)
    producer = agentdeck_producer()["agentdeck"]
    assert producer["installation"] is None
    assert diagnostic(producer, code)["status"] == status
    assert "private" not in json.dumps(producer)


@pytest.mark.parametrize("inventory", [False, True])
def test_unbound_distribution_cannot_attribute_its_commit(tmp_path, monkeypatch, inventory):
    installed(tmp_path, monkeypatch, vcs_metadata(), inventory=inventory)
    shadow = tmp_path / "shadow/agentdeck/__init__.py"
    shadow.parent.mkdir(parents=True)
    shadow.write_text("# shadowed import\n")
    monkeypatch.setattr(agentdeck, "__file__", str(shadow))
    producer = agentdeck_producer()["agentdeck"]
    assert producer["installation"] is None
    code = "distribution_package_mismatch" if inventory else "inventory_missing"
    assert diagnostic(producer, code)


def test_editable_inventory_without_package_does_not_claim_contradiction(tmp_path, monkeypatch):
    _, info = installed(tmp_path, monkeypatch, vcs_metadata())
    (info / "RECORD").write_text("__editable__.agentdeck_ai.pth,,\n")
    producer = agentdeck_producer()["agentdeck"]
    assert producer["installation"] is None
    assert diagnostic(producer, "distribution_binding_unresolved")["status"] == "unavailable"


def test_conflicting_associated_sources_and_versions_are_preserved(tmp_path, monkeypatch):
    path, head = repo(tmp_path / "core", "src/agentdeck/__init__.py")
    installed(tmp_path, monkeypatch, vcs_metadata(), package=path, version="0.3.0")
    producer = agentdeck_producer()["agentdeck"]
    assert producer["source_checkout"]["commit"] == head
    assert producer["installation"]["commit"] == "a" * 40
    assert producer["installation"]["version"] == "0.3.0"
    assert diagnostic(producer, "distribution_version_mismatch")["status"] == "inconsistent"
    assert diagnostic(producer, "commit_mismatch")["status"] == "inconsistent"


def test_distribution_read_failure_does_not_erase_checkout_or_block_session(tmp_path, monkeypatch):
    path, head = repo(tmp_path / "core", "src/agentdeck/__init__.py")
    monkeypatch.setattr(agentdeck, "__file__", str(path))

    def inaccessible(name):
        raise PermissionError("private path or credential must not leak")

    monkeypatch.setattr(metadata, "distribution", inaccessible)
    session = SessionContext.reserve(tmp_path / "runs")
    producer = json.loads(session.record_path.read_bytes())["producer"]["agentdeck"]
    assert producer["source_checkout"]["commit"] == head
    assert producer["installation"] is None
    assert diagnostic(producer, "observation_error")["status"] == "unavailable"
    assert "credential" not in json.dumps(producer)
