"""Scoped fresh imports for trusted, content-addressed authored Python."""

from __future__ import annotations

import hashlib
import importlib.abc
import importlib.machinery
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping

_SOURCE_LOCK = threading.RLock()


def _inside(module: Any, root: Path, directories: dict[Path, Path]) -> bool:
    source = getattr(module, "__file__", None)
    if not isinstance(source, str):
        return False
    try:
        path = Path(source)
        # SDKs load thousands of files from a much smaller set of directories.
        # Resolve each directory once per scan, while still resolving file
        # symlinks individually. Never reuse this cache across scope boundaries.
        parent = directories.get(path.parent)
        if parent is None:
            parent = path.parent.resolve()
            directories[path.parent] = parent
        resolved = path.resolve() if path.is_symlink() else parent / path.name
        return resolved.is_relative_to(root)
    except (OSError, RuntimeError):
        return False


class _SourceBytesLoader(importlib.machinery.SourceFileLoader):
    def __init__(self, fullname: str, path: str, expected_sha256: str | None = None):
        super().__init__(fullname, path)
        self.expected_sha256 = expected_sha256

    def get_code(self, fullname):
        # A timestamp/size-valid cache is not sufficient for a content identity.
        source_path = self.get_filename(fullname)
        source = self.get_data(source_path)
        if (
            self.expected_sha256 is not None
            and hashlib.sha256(source).hexdigest() != self.expected_sha256
        ):
            raise ValueError(f"Authored source identity changed during loading: {source_path}")
        return self.source_to_code(source, source_path)


class _FreshSourceFinder(importlib.abc.MetaPathFinder):
    def __init__(self, root: Path, expected_sources: Mapping[Path, str]):
        self.root = root
        self.expected_sources = expected_sources

    def find_spec(self, fullname, path=None, target=None):
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is not None and isinstance(spec.loader, importlib.machinery.SourceFileLoader):
            origin = Path(spec.origin).resolve() if spec.origin else None
            if origin is not None and origin.is_relative_to(self.root):
                spec.loader = _SourceBytesLoader(
                    fullname, spec.origin, self.expected_sources.get(origin)
                )
                return spec
        return None


@contextmanager
def authored_source(
    root: Path, *, expected_sources: Mapping[Path, str] | None = None
) -> Iterator[None]:
    """Load package-local source freshly, preserving process imports on exit.

    The scope includes invocation so lazy imports use the same package and cannot
    create bytecode in authored source. This is not an execution sandbox.
    """
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"Authored source directory is missing: {root}")
    with _SOURCE_LOCK:
        local_names = {path.stem for path in root.glob("*.py")}
        local_names.update(
            path.name for path in root.iterdir() if path.is_dir() and path.name.isidentifier()
        )

        directories: dict[Path, Path] = {}

        def belongs(name: str, module: Any) -> bool:
            # The framework is the execution authority, never an authored import.
            if name == "agentdeck" or name.startswith("agentdeck."):
                return False
            return name.partition(".")[0] in local_names or _inside(module, root, directories)

        shadowed = {
            name: module for name, module in tuple(sys.modules.items()) if belongs(name, module)
        }
        for name in shadowed:
            sys.modules.pop(name, None)
        previous_path = list(sys.path)
        previous_bytecode = sys.dont_write_bytecode
        finder = _FreshSourceFinder(root, expected_sources or {})
        sys.path.insert(0, str(root))
        sys.meta_path.insert(0, finder)
        sys.dont_write_bytecode = True
        try:
            yield
        finally:
            sys.path[:] = previous_path
            sys.dont_write_bytecode = previous_bytecode
            sys.meta_path.remove(finder)
            # Authored code may have changed a symlink during invocation.
            directories.clear()
            for name, module in tuple(sys.modules.items()):
                if belongs(name, module):
                    sys.modules.pop(name, None)
            sys.modules.update(shadowed)
