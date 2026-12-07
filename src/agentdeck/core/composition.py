"""Bounded source descriptions for native prompt composition (no execution)."""

from __future__ import annotations

import hashlib
import inspect
from pathlib import Path


def text_identity(text):
    """Identify the actual Unicode template encoded as UTF-8."""
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def template_file(path: Path, *, source_root: Path | None = None):
    """Read once, retaining original bytes and existing universal-newline text."""
    path = path.resolve()
    if source_root is not None and not path.is_relative_to(source_root.resolve()):
        raise ValueError(f"Template source must be inside Assembly source root: {path}")
    raw = path.read_bytes()
    content = raw.decode("utf-8")
    text = content.replace("\r\n", "\n").replace("\r", "\n")
    return {
        "kind": "utf8_file",
        "path": str(path.relative_to(source_root.resolve())) if source_root else str(path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
        "content_utf8": content,
        "loaded_text": text,
        "loaded_text_sha256": text_identity(text),
    }


def code_identity(component):
    """Identity of inspectable source, not a certificate of executed bytes."""
    if inspect.ismethod(component):
        component = component.__func__
    target = (
        component
        if inspect.isclass(component) or inspect.isfunction(component)
        else type(component)
    )
    result = {
        "module": target.__module__,
        "qualname": target.__qualname__,
        "scope": "function_source_only" if inspect.isfunction(target) else "class_source_only",
        "sha256": None,
    }
    try:
        result["sha256"] = text_identity(inspect.getsource(target))
    except (OSError, TypeError):
        pass
    return result
