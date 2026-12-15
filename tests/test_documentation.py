"""SPEC-DOCS integrity, safe discovery, and offline CLI contracts."""

import hashlib
import json
from pathlib import Path

import pytest

from agentdeck import __version__
from agentdeck import documentation as docs
from agentdeck._documentation_index import manifest_digest
from agentdeck.cli import main

ROOT = Path(__file__).resolve().parents[1]


def test_doc1_source_parity_and_search():
    index = docs.get_index()
    assert index["package_version"] == __version__
    assert index["manifest_sha256"] == manifest_digest(index)
    expected = {
        path.relative_to(ROOT / "specs").as_posix(): path.read_bytes()
        for path in (ROOT / "specs").rglob("*.md")
        if "drafts" not in path.relative_to(ROOT / "specs").parts and path.name != "SPECS_BUNDLE.md"
    }
    entries = docs.list_documents()
    assert {entry["name"] for entry in entries} == set(expected)
    for entry in entries:
        assert docs._read_bytes(entry) == expected[entry["name"]]
        assert entry["sha256"] == hashlib.sha256(expected[entry["name"]]).hexdigest()
    assert {entry["name"] for entry in docs.list_documents(query="spec-GAME.md")} == {
        "SPEC-GAME.md"
    }
    assert docs.list_documents(query="nonexistent-term-78290") == []
    guides = docs.list_documents(kind="guides")
    assert {entry["name"] for entry in guides} == {
        "README.md",
        "docs/README.md",
        "docs/research-arc.md",
        "docs/local-first.md",
        "docs/releases/0.5.0.md",
        f"docs/releases/{__version__}.md",
        "docs/e2e-hardening-migration.md",
        "docs/checkpoint-and-continuation.md",
        "docs/preparation-and-configuration.md",
        "docs/recording-recovery.md",
        "docs/typesafe.md",
        "CONTRIBUTING.md",
    }
    for entry in guides:
        assert docs._read_bytes(entry) == (ROOT / entry["source_path"]).read_bytes()
    assert docs.read_document("README.md", kind="guides") == (
        ROOT / "README.md"
    ).read_bytes().decode("utf-8")


def test_doc3_export_offline_and_refuse_existing(tmp_path, monkeypatch):
    target = docs.export_documents(tmp_path / "Reference with espaço")
    monkeypatch.setattr(docs, "_resource_root", lambda: target)
    assert docs.verify_documents()["ok"]
    assert docs.read_document("SPEC-GAME.md").startswith("# SPEC-GAME")
    assert "MockPlayer" in docs.read_document("mock_demo.py", kind="examples")
    assert "SimultaneousGame" in docs.read_document("simultaneous_choices.py", kind="examples")
    assert "AgentDeck" in docs.read_document("README.md", kind="guides")
    with pytest.raises(FileExistsError):
        docs.export_documents(target)


def test_doc4_document_corruption_blocks_reads_and_export(tmp_path, monkeypatch):
    source = docs.export_documents(tmp_path / "resources")
    (source / "specs" / "SPEC-GAME.md").write_text("tampered", encoding="utf-8")
    monkeypatch.setattr(docs, "_resource_root", lambda: source)
    assert not docs.verify_documents()["ok"]
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        docs.read_document("SPEC-GAME.md")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        docs.export_documents(tmp_path / "export")
    assert not (tmp_path / "export").exists()


def test_doc4_manifest_corruption_and_version_mismatch(tmp_path, monkeypatch):
    source = docs.export_documents(tmp_path / "resources")
    index_file = source / "documentation-index.json"
    index = json.loads(index_file.read_text(encoding="utf-8"))
    index["documents"][0]["title"] = "Changed title"
    index_file.write_text(json.dumps(index))
    monkeypatch.setattr(docs, "_resource_root", lambda: source)
    with pytest.raises(ValueError, match="manifest SHA-256 mismatch"):
        docs.get_index()
    index["package_version"] = "0.0.0"
    index["manifest_sha256"] = manifest_digest(index)
    index_file.write_text(json.dumps(index))
    with pytest.raises(ValueError, match="version does not match"):
        docs.get_index()


@pytest.mark.parametrize(
    "name", ["../SPEC.md", "/SPEC.md", "C:/SPEC.md", "x\\SPEC.md", "./SPEC.md", "x//SPEC.md", ""]
)
def test_doc6_reject_unsafe_names(name):
    with pytest.raises(ValueError, match="unsafe"):
        docs.read_document(name)


def test_doc6_reject_unsafe_index_even_with_valid_digest(tmp_path, monkeypatch):
    source = docs.export_documents(tmp_path / "resources")
    index_file = source / "documentation-index.json"
    index = json.loads(index_file.read_text(encoding="utf-8"))
    index["documents"][0]["path"] = "../outside.py"
    index["manifest_sha256"] = manifest_digest(index)
    index_file.write_text(json.dumps(index))
    monkeypatch.setattr(docs, "_resource_root", lambda: source)
    with pytest.raises(ValueError, match="unsafe"):
        docs.export_documents(tmp_path / "export")
    assert not (tmp_path / "outside.py").exists()


def test_doc6_export_refuses_dangling_symlink(tmp_path):
    target = tmp_path / "linked"
    try:
        target.symlink_to(tmp_path / "missing", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable on this platform")
    with pytest.raises(FileExistsError):
        docs.export_documents(target)
    assert not (tmp_path / "missing").exists()


def test_doc7_doctor_never_reports_secrets(monkeypatch, capsys):
    secret = "sentinel-never-print-provider-key-29086"
    for name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "TYPESAFE_API_KEY",
    ):
        monkeypatch.setenv(name, secret)
    assert main(["doctor", "--json"]) == 0
    output = capsys.readouterr().out
    assert secret not in output
    report = json.loads(output)
    assert report["data"]["documentation"]["ok"]
    assert set(report["data"]["provider_sdks"]) == {
        "openai",
        "anthropic",
        "google",
        "ollama",
        "typesafe",
    }
    assert all(isinstance(value, bool) for value in report["data"]["provider_sdks"].values())


@pytest.mark.parametrize("present", [False, True])
def test_doctor_reports_optional_typesafe_sdk_without_importing_it(monkeypatch, present):
    from agentdeck.documentation import doctor

    queried = []

    def find_spec(module):
        queried.append(module)
        return object() if module == "typesafe_sdk" and present else None

    monkeypatch.setattr("agentdeck.documentation.importlib.util.find_spec", find_spec)
    providers = doctor()["provider_sdks"]
    assert providers["typesafe"] is present
    assert "typesafe_sdk" in queried
    assert not any(value for name, value in providers.items() if name != "typesafe")


def test_docs_cli_list_show_export_and_error(tmp_path, capsys):
    assert main(["docs", "list", "--query", "SPEC-GAME.md", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["data"]["documents"]) == 1
    assert main(["docs", "show", "SPEC-GAME.md"]) == 0
    assert capsys.readouterr().out.startswith("# SPEC-GAME")
    assert main(["docs", "export", str(tmp_path / "references"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert main(["docs", "show", "missing.md", "--json"]) == 2
    assert not json.loads(capsys.readouterr().out)["ok"]


def test_missing_resources_are_not_a_valid_empty_collection(monkeypatch):
    def missing():
        raise FileNotFoundError("missing documentation")

    monkeypatch.setattr(docs, "_resource_root", missing)
    assert docs.verify_documents() == {
        "ok": False,
        "document_count": 0,
        "manifest_sha256": None,
        "diagnostics": ["missing documentation"],
    }
