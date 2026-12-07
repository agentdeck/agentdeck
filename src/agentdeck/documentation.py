"""Version-matched, offline specification and example discovery (SPEC-DOCS)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import platform
import shutil
import sys
from importlib import resources
from pathlib import Path
from typing import Any

from ._documentation_index import build_index, manifest_digest, safe_name


def _source_root() -> Path | None:
    root = Path(__file__).resolve().parents[2]
    if (root / "pyproject.toml").is_file() and (root / "specs" / "SPEC.md").is_file():
        return root
    return None


def _resource_root():
    package = resources.files("agentdeck")
    if package.joinpath("documentation-index.json").is_file():
        return package
    source = _source_root()
    if source is not None:
        return source
    raise FileNotFoundError("AgentDeck documentation resources are missing; reinstall the package")


def get_index() -> dict[str, Any]:
    """Return the versioned document index; no credentials or network are used."""
    from . import __version__

    root = _resource_root()
    index_path = root.joinpath("documentation-index.json")
    if index_path.is_file():
        index = json.loads(index_path.read_text(encoding="utf-8"))
    else:
        index = build_index(Path(root), __version__)
    if not isinstance(index, dict) or index.get("schema_version") != 1:
        raise ValueError("unsupported AgentDeck documentation index schema")
    if index.get("package_version") != __version__:
        raise ValueError("documentation version does not match AgentDeck")
    if index.get("manifest_sha256") != manifest_digest(index):
        raise ValueError("documentation manifest SHA-256 mismatch")
    if not isinstance(index.get("documents"), list):
        raise ValueError("documentation index requires a document list")
    seen = set()
    for entry in index["documents"]:
        if not isinstance(entry, dict):
            raise ValueError("documentation index requires document objects")
        path = entry.get("path", "")
        name = entry.get("name", "")
        source_path = entry.get("source_path", "")
        if (
            entry.get("kind") not in ("specs", "examples", "guides")
            or not safe_name(name)
            or not safe_name(path)
            or not safe_name(source_path)
            or path != f"{entry['kind']}/{name}"
            or source_path != (name if entry["kind"] == "guides" else path)
            or path in seen
        ):
            raise ValueError("unsafe or duplicate documentation resource path")
        seen.add(path)
    if "specs/SPEC.md" not in seen:
        raise ValueError("documentation index omits canonical SPEC.md")
    return index


def list_documents(*, kind: str = "specs", query: str | None = None) -> list[dict[str, Any]]:
    """Search names, titles and purposes without loading all document contents."""
    _check_kind(kind)
    needle = query.casefold() if query else ""
    return [
        entry
        for entry in get_index()["documents"]
        if entry["kind"] == kind
        and needle
        in " ".join(str(entry[field]) for field in ("name", "title", "purpose")).casefold()
    ]


def _check_kind(kind: str) -> None:
    if kind not in ("specs", "examples", "guides"):
        raise ValueError("document kind must be 'specs', 'examples', or 'guides'")


def _read_bytes(entry: dict[str, Any], root=None) -> bytes:
    if root is None:
        root = _resource_root()
    resource_path = entry["source_path"] if root == _source_root() else entry["path"]
    raw = root.joinpath(*resource_path.split("/")).read_bytes()
    if len(raw) != entry["size_bytes"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError(f"documentation SHA-256 mismatch: {entry['path']}")
    return raw


def read_document(name: str, *, kind: str = "specs") -> str:
    """Read one explicitly selected UTF-8 document after verifying its digest."""
    _check_kind(kind)
    if not safe_name(name):
        raise ValueError("unsafe documentation name")
    for entry in get_index()["documents"]:
        if entry["kind"] == kind and entry["name"] == name:
            return _read_bytes(entry).decode("utf-8")
    raise FileNotFoundError(f"unknown {kind} document: {name}")


def verify_documents() -> dict[str, Any]:
    """Verify the manifest and every resource without executing any example."""
    diagnostics = []
    count = 0
    manifest = None
    try:
        index = get_index()
        manifest = index["manifest_sha256"]
        root = _resource_root()
        for entry in index["documents"]:
            try:
                _read_bytes(entry, root)
                count += 1
            except (OSError, ValueError, KeyError) as exc:
                diagnostics.append(str(exc))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        diagnostics.append(str(exc))
    return {
        "ok": not diagnostics,
        "document_count": count,
        "manifest_sha256": manifest,
        "diagnostics": diagnostics,
    }


def export_documents(destination: str | Path) -> Path:
    """Copy all references into a new directory, refusing corrupt resources."""
    index = get_index()
    root = _resource_root()
    # Verify before creating an output directory, including in partial corruption.
    payloads = [(entry["path"], _read_bytes(entry, root)) for entry in index["documents"]]
    # Keep the requested final component so even a dangling symlink is refused.
    target = Path(destination).absolute()
    target.mkdir(parents=True, exist_ok=False)
    try:
        for name, raw in payloads:
            path = target.joinpath(*name.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        (target / "documentation-index.json").write_text(
            json.dumps(index, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        shutil.rmtree(target)
        raise
    return target


def doctor() -> dict[str, Any]:
    """Report local capabilities without inspecting or printing credentials."""
    from . import __version__

    providers = {}
    for name, module in (
        ("openai", "openai"),
        ("anthropic", "anthropic"),
        ("google", "google.genai"),
        ("ollama", "ollama"),
        ("typesafe", "typesafe_sdk"),
    ):
        try:
            providers[name] = importlib.util.find_spec(module) is not None
        except (ImportError, ModuleNotFoundError, ValueError):
            providers[name] = False
    return {
        "agentdeck_version": __version__,
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "platform": sys.platform,
        "machine": platform.machine(),
        "documentation": verify_documents(),
        "provider_sdks": providers,
    }


def configure_parser(commands) -> None:
    """Register additive documentation commands on the existing CLI."""
    docs = commands.add_parser("docs", help="discover local version-matched specs and examples")
    actions = docs.add_subparsers(dest="docs_command", required=True)
    listing = actions.add_parser("list", help="search the local documentation index")
    listing.add_argument("--kind", choices=("specs", "examples", "guides"), default="specs")
    listing.add_argument("--query")
    showing = actions.add_parser("show", help="read one local document")
    showing.add_argument("name")
    showing.add_argument("--kind", choices=("specs", "examples", "guides"), default="specs")
    exporting = actions.add_parser("export", help="copy references into a new workspace directory")
    exporting.add_argument("destination")
    diagnosis = commands.add_parser("doctor", help="check local runtime and documentation")
    for parser in (listing, showing, exporting, diagnosis):
        parser.add_argument("--json", action="store_true", help="emit one JSON document")


def execute_cli(args) -> int:
    """Execute local discovery commands using their own stable JSON envelope."""
    command = "doctor" if args.command == "doctor" else f"docs.{args.docs_command}"
    diagnostics = []
    ok = True
    try:
        if command == "doctor":
            data = doctor()
            ok = data["documentation"]["ok"]
            diagnostics = data["documentation"]["diagnostics"]
        elif command == "docs.list":
            index = get_index()
            data = {
                "package_version": index["package_version"],
                "source_commit": index["source_commit"],
                "source_dirty": index["source_dirty"],
                "manifest_sha256": index["manifest_sha256"],
                "documents": list_documents(kind=args.kind, query=args.query),
            }
        elif command == "docs.show":
            data = {
                "name": args.name,
                "kind": args.kind,
                "content": read_document(args.name, kind=args.kind),
            }
        else:
            data = {"destination": str(export_documents(args.destination))}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        ok = False
        data = {}
        diagnostics = [str(exc)]
    if args.json:
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "command": command,
                    "ok": ok,
                    "data": data,
                    "diagnostics": diagnostics,
                },
                ensure_ascii=False,
            )
        )
    elif not ok:
        print("; ".join(diagnostics), file=sys.stderr)
    elif command == "docs.show":
        print(data["content"], end="")
    elif command == "docs.list":
        for entry in data["documents"]:
            print(f"{entry['name']}\t{entry['title']}")
    elif command == "docs.export":
        print(data["destination"])
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0 if ok else 2
