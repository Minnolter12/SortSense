"""Logging to a small rotating file on this computer, for diagnosing problems in the packaged app."""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from app.config import settings


def setup_logging() -> None:
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:  # the packaged Windows app has no console
        handlers.append(logging.StreamHandler())
    try:
        folder = settings.state_file.parent
        folder.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(folder / "sortsense.log", maxBytes=1_000_000, backupCount=2,
                                            encoding="utf-8", delay=True))
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, handlers=handlers or [logging.NullHandler()],
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
