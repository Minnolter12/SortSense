"""
SortSense proposals: the layer between analysis and file moves.

A Proposal is *only a suggestion*. Nothing touches the filesystem until it is approved
(by the user, or by the engine when it does not need review) and
``ProposalManager.execute_approved`` is called. Execution goes
through SafeFileExecutor, so path validation, collision safety, history and Undo
all apply. Pure Python: no Tk, no Ollama.
"""
from __future__ import annotations

import itertools
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from app.config import settings
from app.intent.path_validator import PathValidator
from app.naming import choose_filename, clean_filename, clean_folder_name

if TYPE_CHECKING:
    from app.analysis_models import DocumentAnalysis
    from app.document import NormalizedDocument
    from app.folder_index import FolderIndex
    from app.intent.executor import SafeFileExecutor
    from app.intent.models import OrganizationRule

logger = logging.getLogger(__name__)

PENDING, APPROVED, REJECTED, EXECUTED, FAILED = "pending", "approved", "rejected", "executed", "failed"
EXECUTING = "executing"

_ids = itertools.count(1)


@dataclass(frozen=True)
class RuleOutcome:
    """What the user's saved rules decided for one document."""
    rule: "OrganizationRule | None" = None
    destination: Path | None = None        # None => the rule only affects naming
    filename: str | None = None
    certain: bool = True                   # matched on facts, not on a weak classification
    warnings: tuple[str, ...] = ()
    needs_review: bool = False


@dataclass
class Proposal:
    source_path: Path
    original_name: str
    proposed_name: str
    category: str
    destination_dir: Path | None          # None => user must choose a destination
    confidence: float
    evidence: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    engine: str = "deterministic"
    needs_review: bool = True
    status: str = PENDING
    error: str | None = None
    operation_id: str | None = None
    executed_path: Path | None = None
    rule: "OrganizationRule | None" = None
    id: int = field(default_factory=lambda: next(_ids))

    @property
    def renamed(self) -> bool:
        return self.proposed_name != self.original_name


def build_proposal(
    document: "NormalizedDocument",
    analysis: "DocumentAnalysis",
    base_dir: Path | None = None,
    threshold: float | None = None,
    outcome: RuleOutcome | None = None,
    folder_index: "FolderIndex | None" = None,
) -> Proposal:
    """
    Turn an analysis into a Proposal. Never invents a category.

    Destination, in order: the user's rule, an existing folder that fits, then
    ``<base>/<category>``. With none of those the destination is left to the user.
    An explicit rule that matched on facts is followed whatever the classifier's
    confidence; everything else must reach the threshold or wait for review.
    """
    from app.validation import validate_analysis

    base = Path(base_dir or settings.sorted_base_dir)
    thr = settings.confidence_threshold if threshold is None else threshold
    source = Path(document.file_path)
    warnings: list[str] = []
    evidence = list(analysis.evidence or [])
    confidence = analysis.confidence
    ruled = outcome is not None and outcome.rule is not None

    validation = validate_analysis(document, analysis)
    warnings += [f"Validation: {issue}" for issue in validation.issues]
    # A wrong extension is corrected by the naming policy, so it is not a reason to stop
    critical = [i for i in validation.issues if "does not end with correct extension" not in i]

    unknown = (
        analysis.category.strip().lower() in {"", "general"}
        or analysis.document_type == "Unclassified"
        or analysis.confidence < 0.35
        or document.extraction_status != "ok"
    )
    if document.extraction_status not in ("ok", "unsupported"):
        warnings.append(f"Could not read content ({document.extraction_status}); original name kept.")

    name = choose_filename(source.name, analysis.new_filename if document.extraction_status == "ok" else "")
    category = "Unclassified" if unknown else clean_folder_name(analysis.category, "Unsorted")
    destination: Path | None = None
    needs_review = False

    if ruled:
        evidence.append(f"Matched saved rule '{outcome.rule.rule_name}'")
        name = outcome.filename or name
    if outcome is not None:
        warnings += outcome.warnings
        needs_review = outcome.needs_review

    if ruled and outcome.destination is not None:
        destination = Path(outcome.destination)
        category = analysis.category if not unknown else outcome.rule.rule_name
        needs_review = needs_review or not outcome.certain
    else:
        match = folder_index.match(document, analysis) if folder_index else None
        if match and match.ambiguous:
            needs_review = True
            warnings.append("Several folders fit equally well: "
                            + ", ".join(str(p) for p in (match.path, *match.alternatives)))
        if match:
            destination, confidence = match.path, match.confidence
            category = match.path.name if unknown else category
            evidence.append(match.reason)
        elif unknown:
            warnings.append("Not confident enough to suggest a category - choose a destination yourself.")
        else:
            destination = base / category
        needs_review = needs_review or destination is None or confidence < thr
        if confidence < thr:
            warnings.append(f"Confidence {confidence:.2f} is below the review threshold {thr:.2f}.")

    proposal = Proposal(source, source.name, name, category, destination, confidence, evidence, warnings,
                        analysis.source or "deterministic", needs_review=needs_review or bool(critical),
                        rule=outcome.rule if ruled else None)
    if destination is not None and (destination / name).exists():
        proposal.warnings.append("A file with this name already exists there; a numbered copy will be created.")
    return proposal


class ProposalManager:
    """Holds proposals, applies user edits, executes only approved ones."""

    def __init__(self, executor: "SafeFileExecutor | None" = None, base_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._items: dict[int, Proposal] = {}
        self._executor = executor
        self.base_dir = Path(base_dir or settings.sorted_base_dir)

    # -- queue ---------------------------------------------------------------
    def add(self, proposal: Proposal) -> Proposal:
        with self._lock:
            for old in list(self._items.values()):
                if old.source_path == proposal.source_path and old.status in (PENDING, APPROVED):
                    del self._items[old.id]
            self._items[proposal.id] = proposal
            return proposal

    def get(self, pid: int) -> Proposal | None:
        with self._lock:
            return self._items.get(pid)

    def items(self, status: str | None = None) -> list[Proposal]:
        with self._lock:
            return [p for p in self._items.values() if status is None or p.status == status]

    def counts(self) -> dict[str, int]:
        with self._lock:
            out = {s: 0 for s in (PENDING, APPROVED, REJECTED, EXECUTING, EXECUTED, FAILED)}
            for p in self._items.values():
                out[p.status] += 1
            return out

    def remove(self, pid: int) -> None:
        with self._lock:
            self._items.pop(pid, None)

    # -- user edits ----------------------------------------------------------
    def set_name(self, pid: int, name: str) -> Proposal:
        with self._lock:
            p = self._require_open(pid)
            p.proposed_name = clean_filename(name, p.original_name)
            return p

    def set_destination(self, pid: int, directory: str | Path) -> Proposal:
        with self._lock:
            p = self._require_open(pid)
            res = PathValidator.validate_destination_path(directory)
            if not res.valid:
                raise ValueError("; ".join(res.issues))
            p.destination_dir = res.resolved_path
            p.category = res.resolved_path.name or p.category
            p.needs_review = False if p.confidence >= settings.confidence_threshold else p.needs_review
            return p

    def set_category(self, pid: int, category: str) -> Proposal:
        """Change the category; destination becomes <base>/<category>."""
        folder = clean_folder_name(category)
        if not folder:
            raise ValueError("Category cannot be empty.")
        with self._lock:
            p = self._require_open(pid)
            p.category = folder
            p.destination_dir = self.base_dir / folder
            return p

    def approve(self, pid: int) -> Proposal:
        with self._lock:
            p = self._require_open(pid)
            if p.destination_dir is None:
                raise ValueError("Choose a destination folder before approving.")
            p.status = APPROVED
            return p

    def reject(self, pid: int) -> Proposal:
        """Rejected files are never touched."""
        with self._lock:
            p = self._require_open(pid)
            p.status = REJECTED
            return p

    def approve_many(self, pids: list[int]) -> tuple[list[int], dict[int, str]]:
        done: list[int] = []
        errors: dict[int, str] = {}
        for pid in pids:
            try:
                self.approve(pid)
                done.append(pid)
            except ValueError as exc:
                errors[pid] = str(exc)
        return done, errors

    def _require_open(self, pid: int) -> Proposal:
        p = self._items.get(pid)
        if p is None:
            raise KeyError(f"Unknown proposal {pid}")
        if p.status in (EXECUTING, EXECUTED):
            raise ValueError("Proposal already executed.")
        return p

    # -- execution -----------------------------------------------------------
    def execute_approved(self, ids: list[int] | None = None) -> tuple[int, int, list[str]]:
        """Move ONLY approved proposals. Returns (succeeded, failed, errors)."""
        if self._executor is None:
            from app.intent.executor import SafeFileExecutor
            self._executor = SafeFileExecutor()
        ok = bad = 0
        errors: list[str] = []
        with self._lock:
            targets = [p for p in self._items.values()
                       if p.status == APPROVED and (ids is None or p.id in ids)]
            for p in targets:  # claimed: a second concurrent call must not run them again
                p.status = EXECUTING
        for p in targets:
            try:
                if p.destination_dir is None:
                    raise ValueError("No destination chosen.")
                record = self._executor.execute_move(
                    p.source_path, Path(p.destination_dir), p.proposed_name, rule=p.rule,
                    mode_name="rule" if p.rule else p.engine)
                p.status, p.operation_id, p.error = EXECUTED, record.operation_id, None
                p.executed_path = Path(record.destination_path)
                ok += 1
            except Exception as exc:  # partial failure: keep going, report it
                p.status, p.error = FAILED, str(exc)
                errors.append(f"{p.original_name}: {exc}")
                bad += 1
        return ok, bad, errors
