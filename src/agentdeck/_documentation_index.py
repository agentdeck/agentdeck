"""Pure-stdlib metadata shared by package builds and editable documentation."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

EXAMPLE_NAMES = (
    "mock_demo.py",
    "first_game_walkthrough.py",
    "prepared_assembly.py",
    "replay_minimal.py",
    "local_first_demo.py",
    "simultaneous_choices.py",
    "battle_teams.py",
    "checkpoint_match.py",
)
GUIDE_NAMES = (
    "README.md",
    "docs/README.md",
    "docs/research-arc.md",
    "docs/local-first.md",
    "docs/releases/0.5.0.md",
    "docs/releases/0.6.0.md",
    "docs/e2e-hardening-migration.md",
    "docs/checkpoint-and-continuation.md",
    "docs/preparation-and-configuration.md",
    "docs/recording-recovery.md",
    "docs/typesafe.md",
    "CONTRIBUTING.md",
)
PROVENANCE_FILE = "distribution-provenance.json"


def safe_name(name: str) -> bool:
    """Accept only portable, non-traversing resource names."""
    return (
        isinstance(name, str)
        and bool(name)
        and "\\" not in name
        and ":" not in name
        and not PurePosixPath(name).is_absolute()
        and all(part not in ("", ".", "..") for part in name.split("/"))
    )


def manifest_digest(index: dict[str, Any]) -> str:
    payload = {key: value for key, value in index.items() if key != "manifest_sha256"}
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def provenance(root: Path) -> dict[str, Any]:
    """Retain sdist provenance; never infer a commit from the parent repository."""
    saved = root / PROVENANCE_FILE
    if saved.is_file():
        return json.loads(saved.read_text(encoding="utf-8"))
    if not (root / ".git").exists():
        return {"source_commit": None, "source_dirty": None}
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], stderr=subprocess.DEVNULL, text=True
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=normal"],
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
        )
    except (OSError, subprocess.CalledProcessError):
        return {"source_commit": None, "source_dirty": None}
    return {"source_commit": commit, "source_dirty": dirty}


def source_documents(root: Path) -> list[tuple[str, str, Path]]:
    specs = root / "specs"
    if not (specs / "SPEC.md").is_file():
        raise FileNotFoundError("canonical specs/SPEC.md is missing")
    result = []
    for path in specs.rglob("*.md"):
        relative = path.relative_to(specs)
        if "drafts" not in relative.parts and path.name != "SPECS_BUNDLE.md":
            result.append(("specs", relative.as_posix(), path))
    examples = root / "examples"
    for name in EXAMPLE_NAMES:
        path = examples / name
        if path.is_file():
            result.append(("examples", name, path))
    for name in GUIDE_NAMES:
        path = root / name
        if not path.is_file():
            raise FileNotFoundError(f"canonical guide is missing: {name}")
        result.append(("guides", name, path))
    return sorted(result)


def build_index(root: Path, version: str) -> dict[str, Any]:
    identity = provenance(root)
    commit = identity["source_commit"] or "main"
    documents = []
    for kind, name, path in source_documents(root):
        raw = path.read_bytes()
        content = raw.decode("utf-8")
        title_match = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
        version_match = re.search(r"^>\s*Version:\s*(\S+)", content, re.MULTILINE)
        if version_match is None:
            version_match = re.search(r"\bv(\d+\.\d+(?:\.\d+)?)\b", content[:1000])
        purpose_match = re.search(
            r"^##\s+(?:1\.?\s+)?Purpose[^\n]*\n+([^#]+)", content, re.MULTILINE
        )
        purpose = " ".join(purpose_match.group(1).strip().split()) if purpose_match else ""
        title = title_match.group(1).strip() if title_match else path.stem
        if path.suffix == ".py":
            docstring = ast.get_docstring(ast.parse(content)) or ""
            paragraphs = docstring.strip().split("\n", 1)
            if paragraphs[0]:
                title = paragraphs[0]
                purpose = " ".join(docstring.split())
        if not purpose:
            purpose_header = re.search(r"^>\s*Purpose:\s*(.+)", content, re.MULTILINE)
            purpose = purpose_header.group(1).strip() if purpose_header else title
        documents.append(
            {
                "kind": kind,
                "name": name,
                "path": f"{kind}/{name}",
                "source_path": path.relative_to(root).as_posix(),
                "title": title,
                "purpose": purpose[:800],
                "version": version_match.group(1) if version_match else None,
                "canonical": f"https://github.com/agentdeck/agentdeck/blob/{commit}/{path.relative_to(root).as_posix()}",
                "size_bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    index = {
        "schema_version": 1,
        "package_version": version,
        **identity,
        "documents": documents,
    }
    index["manifest_sha256"] = manifest_digest(index)
    return index
