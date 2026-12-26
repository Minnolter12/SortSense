"""One running SortSense per user: two watchers on one folder would race for every file."""
from __future__ import annotations

import logging
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

_held = None  # open for as long as this process runs; the system releases it even after a crash


def acquire(lock_file: Path | None = None) -> bool:
    """False when another SortSense that organizes files is already running."""
    global _held
    path = lock_file or settings.state_file.with_name("sortsense.lock")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a+b")
    except OSError as exc:
        logger.warning("Cannot check for another running copy: %s", exc)
        return True
    try:
        try:
            import msvcrt
        except ImportError:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return False
    _held = handle
    return True


def release() -> None:
    global _held
    handle, _held = _held, None
    if handle is not None:
        handle.close()
