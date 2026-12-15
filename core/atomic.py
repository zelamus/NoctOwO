"""atomic.py - write one file through a temporary file.

The write goes to a temporary file in the target folder.
The helper flushes the file and syncs it to disk.
The helper then renames the temporary file over the target.
The helper syncs the parent folder after the rename.
A fault during the write removes the temporary file.
The target keeps the old content after a fault.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import IO

Writer = Callable[[IO[str]], None]


def _fsync_parent(parent: Path) -> None:
    """Sync one folder to disk. A folder sync fault does not fail the write."""
    with contextlib.suppress(OSError):
        fd = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)


def write_atomic(
    target: str | os.PathLike,
    writer: Writer | str | bytes,
    *,
    file_mode: int | None = None,
    mode: int | None = None,
    prefix: str | None = None,
    suffix: str = ".tmp",
) -> Path:
    """Write ``target`` atomically. Return the target path.

    ``writer`` gets the open text file and writes the content.
    A string or a bytes value writes that value as the content.
    ``file_mode`` sets the file mode on POSIX before the rename.
    ``mode`` is an alias for ``file_mode``.
    """
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=prefix if prefix is not None else path.name + ".",
        suffix=suffix,
        dir=str(path.parent),
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            if isinstance(writer, str):
                handle.write(writer)
            elif isinstance(writer, (bytes, bytearray)):
                handle.write(bytes(writer).decode("utf-8"))
            else:
                writer(handle)
            handle.flush()
            os.fsync(handle.fileno())
        chosen_mode = file_mode if file_mode is not None else mode
        if chosen_mode is not None and os.name == "posix":
            os.chmod(tmp, chosen_mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _fsync_parent(path.parent)
    return path


atomic_write = write_atomic
