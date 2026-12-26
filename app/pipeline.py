"""
SortSense processing pipeline (no GUI):

  file -> wait until written -> ingest -> analyze -> rules -> existing folders -> Proposal.
It never moves anything; see ``app/engine.py`` for the service that does.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from app.analyzer import safe_analyze_document
from app.heuristics import deterministic_analyze_document
from app.ingestion import ingest_file
from app.proposals import Proposal, RuleOutcome, build_proposal

if TYPE_CHECKING:
    from app.analysis_models import DocumentAnalysis
    from app.document import NormalizedDocument
    from app.folder_index import FolderIndex

logger = logging.getLogger(__name__)

SUPPORTED_EXTS = {".pdf", ".txt", ".md"}
# Browser/partial-download markers: never process these.
PARTIAL_SUFFIXES = (".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload")

RuleHook = Callable[["NormalizedDocument", "DocumentAnalysis"], "RuleOutcome | None"]


def is_partial_download(path: Path) -> bool:
    return path.name.lower().endswith(PARTIAL_SUFFIXES)


def _download_in_progress(path: Path) -> bool:
    """Firefox creates 'file.pdf' (empty) next to 'file.pdf.part' while it downloads."""
    return any(path.with_name(path.name + suffix).exists() for suffix in PARTIAL_SUFFIXES)


def wait_until_stable(path: Path, checks: int = 3, interval: float = 0.4, timeout: float = 3600.0,
                      should_stop: Callable[[], bool] | None = None) -> bool:
    """
    True once the file has stopped changing (finished writing).

    An empty file gets a longer grace period, since most are placeholders for a
    download that has not started writing yet.
    """
    deadline = time.monotonic() + timeout
    last = None
    stable = 0
    while time.monotonic() < deadline and not (should_stop and should_stop()):
        try:
            stat = path.stat()
        except OSError:
            return False
        state = (stat.st_size, stat.st_mtime_ns)
        stable = stable + 1 if state == last and not _download_in_progress(path) else 0
        last = state
        if stable >= (checks if stat.st_size else checks * 4):
            return True
        time.sleep(interval)
    return False


def process_file(
    path: str | Path,
    base_dir: Path | None = None,
    rule_hook: RuleHook | None = None,
    wait: bool = True,
    folder_index: "FolderIndex | None" = None,
    should_stop: Callable[[], bool] | None = None,
) -> Proposal | None:
    """
    Analyze one file and return a Proposal (or None if it should be ignored).

    Types SortSense cannot read (images, archives...) are ignored unless one of the
    user's rules claims them.
    """
    path = Path(path)
    supported = path.suffix.lower() in SUPPORTED_EXTS
    if is_partial_download(path) or (not supported and rule_hook is None):
        return None
    if wait and not wait_until_stable(path, should_stop=should_stop):
        logger.warning("File disappeared or never became stable, skipping: %s", path)
        return None
    document = ingest_file(path)
    if document.extraction_status == "missing":
        return None
    try:
        analysis = safe_analyze_document(document)
    except Exception as exc:  # defensive: never let one file kill the worker
        logger.warning("Analysis failed for %s (%s); using deterministic", path.name, exc)
        analysis = deterministic_analyze_document(document)
    outcome = None
    if rule_hook is not None:
        try:
            outcome = rule_hook(document, analysis)
        except Exception as exc:
            # The user's rule may well apply, so do not file this somewhere else behind their back
            logger.exception("Rule matching failed for %s", path.name)
            outcome = RuleOutcome(warnings=(f"Your rules could not be checked: {exc}",), needs_review=True)
    if not supported and (outcome is None or (outcome.rule is None and not outcome.needs_review)):
        return None
    return build_proposal(document, analysis, base_dir=base_dir, outcome=outcome, folder_index=folder_index)
