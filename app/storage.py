"""Small JSON files in the user's data folder: atomic writes, and unreadable files are kept aside."""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)


def write_json(path: Path, data: object) -> None:
    """Replace *path* in one step, so a crash or full disk never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def set_aside_corrupt(path: Path) -> None:
    """Keep an unreadable rules/history file as '<name>.corrupt' so the next save cannot erase it."""
    try:
        backup = path.with_name(path.name + ".corrupt")
        counter = 1
        while backup.exists():
            backup = path.with_name(f"{path.name}.corrupt{counter}")
            counter += 1
        path.replace(backup)
        logger.error("Unreadable file kept as %s", backup)
    except OSError as exc:
        logger.error("Could not set aside %s: %s", path, exc)


def read_json_object(path: Path) -> dict:
    """The saved object, or {} when there is none. A damaged file is kept as '<name>.corrupt'."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
        reason = "not a JSON object"
    except FileNotFoundError:
        return {}
    except OSError as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return {}
    except ValueError as exc:
        reason = str(exc)
    logger.warning("Ignoring damaged %s (%s)", path, reason)
    set_aside_corrupt(path)
    return {}
