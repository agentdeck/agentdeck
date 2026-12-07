"""Durable JSON writes: immutable facts and replaceable Session projections."""

import errno
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

from .configuration import canonical_bytes

_Result = TypeVar("_Result")


def _retry_windows_projection_io(operation: Callable[[], _Result]) -> _Result:
    """Bound transient Windows sharing denials; persistent storage errors remain errors."""
    for attempt in range(6):
        try:
            return operation()
        except PermissionError as exc:
            if (
                sys.platform != "win32"
                or exc.errno not in (errno.EACCES, errno.EPERM)
                or attempt == 5
            ):
                raise
            time.sleep(0.005 * (2**attempt))
    raise AssertionError("unreachable")


def read_json_projection(path: Path) -> Any:
    """Read one complete disk projection; never retry malformed JSON."""
    return json.loads(_retry_windows_projection_io(path.read_bytes))


def replace_projection_file(source: str | Path, destination: str | Path) -> None:
    """Retry only installing the same flushed bytes, never the producing execution."""
    _retry_windows_projection_io(lambda: os.replace(source, destination))


def write_once(path: Path, value: Any, *, identical_ok: bool = True) -> None:
    """Install flushed bytes without replacing a prior identity or racing writer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = canonical_bytes(value) + b"\n"
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError as exc:
            if not identical_ok or path.is_symlink() or path.read_bytes() != data:
                raise ValueError(
                    f"File already exists with different content or ownership: {path}"
                ) from exc
        if hasattr(os, "O_DIRECTORY"):
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def replace_atomic(path: Path, value: Any) -> None:
    """Replace a projection with flushed bytes; never use for immutable facts."""
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(canonical_bytes(value) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        replace_projection_file(temporary, path)
        if hasattr(os, "O_DIRECTORY"):
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)
