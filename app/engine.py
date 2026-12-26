"""
SortSense service layer: everything the app does, without a UI.

A frontend (the current GUI, the CLI, or a future one) creates one SortSenseEngine,
passes ``on_result`` to hear about processed files, and calls the methods below.
Nothing here depends on a UI toolkit, and nothing requires AI.

    engine = SortSenseEngine(on_result=print)
    engine.add_instruction("Put all electricity bills in Utilities by year")
    engine.start()
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable

from app.config import settings
from app.folder_index import FolderIndex
from app.intent.destination_resolver import DestinationResolver
from app.intent.executor import HistoryManager, SafeFileExecutor
from app.intent.folder_browser import FolderBrowser
from app.intent.instruction_parser import InstructionParser
from app.intent.models import AcademicYearConfig, OrganizationRule
from app.intent.planner import OrganizationPlanner
from app.intent.rule_manager import RuleManager
from app.intent.rule_matcher import RuleMatcher
from app.pipeline import IMAGE_EXTS, SUPPORTED_EXTS, process_file
from app.proposals import APPROVED, FAILED, PENDING, Proposal, ProposalManager, RuleOutcome
from app.storage import read_json_object, write_json
from app.watcher import start_watcher

if TYPE_CHECKING:
    from app.analysis_models import DocumentAnalysis
    from app.document import NormalizedDocument
    from app.events import FileEvent

logger = logging.getLogger(__name__)


class SortSenseEngine:
    """
    Watches folders, files what it is sure about, queues the rest for review.

    Callbacks run on worker threads; a UI must marshal them to its own thread.
      on_event(FileEvent)              a file was noticed
      on_result(Proposal)              handled: status is executed, failed or pending (needs review)
      on_skipped(path, reason)         ignored
    """

    def __init__(
        self,
        rule_manager: RuleManager | None = None,
        history_manager: HistoryManager | None = None,
        base_dir: Path | None = None,
        watch_dirs: Iterable[Path] | None = None,
        folder_roots: Iterable[Path] | None = None,
        auto_organize: bool | None = None,
        on_event: Callable[["FileEvent"], None] | None = None,
        on_result: Callable[[Proposal], None] | None = None,
        on_skipped: Callable[[Path, str], None] | None = None,
        workers: int = 8,
        state_file: Path | None = None,
        remember: bool = True,
    ) -> None:
        """
        Folders left out follow the settings, including later changes (see apply_settings).
        ``remember`` keeps the review queue across restarts, and lets the next start handle
        files that arrived while SortSense was closed.
        """
        self._follow_base, self._follow_auto = base_dir is None, auto_organize is None
        self._folder_roots = list(folder_roots) if folder_roots is not None else None
        self._state_file = (Path(state_file or settings.state_file)) if remember else None
        self.base_dir = Path(base_dir or settings.sorted_base_dir).expanduser().resolve()
        self._watch_dirs = {Path(d).expanduser().resolve() for d in watch_dirs} if watch_dirs is not None else None
        self.auto_organize = settings.auto_organize if auto_organize is None else auto_organize
        self.on_event, self.on_result, self.on_skipped = on_event, on_result, on_skipped

        self.academic_config = AcademicYearConfig(start_month=settings.academic_year_start_month)
        self.rules = rule_manager or RuleManager()
        self.history = history_manager or HistoryManager()
        self.executor = SafeFileExecutor(self.history)
        self.proposals = ProposalManager(self.executor, base_dir=self.base_dir)
        self.parser = InstructionParser(self.academic_config)
        self.matcher = RuleMatcher(self.academic_config)
        self.folders = self._new_folder_index()
        self.resolver = DestinationResolver(self.base_dir, self.folders)
        self.planner = OrganizationPlanner(self.rules, self.matcher, self.resolver, self.parser, self.academic_config)

        self._workers = workers
        self._pool: ThreadPoolExecutor | None = None
        self._observer = None
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._active: dict[Path, bool] = {}  # path being processed -> changed again meanwhile
        self._queued_at: dict[Path, float] = {}
        self._state_lock = threading.Lock()
        self._restored: dict[Path, tuple[int, int]] = {}  # files put back by undo -> (size, mtime)

    # -- lifecycle -------------------------------------------------------------
    @property
    def watch_dirs(self) -> set[Path]:
        return self._watch_dirs if self._watch_dirs is not None else settings.watched_dirs

    @property
    def running(self) -> bool:
        return self._observer is not None

    def start(self) -> None:
        """Start watching for new downloads, and handle those that arrived since the last run."""
        self._stopping = threading.Event()  # workers of an earlier run keep their own, already set
        self.folders.set_exclude(self.watch_dirs)  # may have changed in settings
        if self._observer is None:
            self._observer = start_watcher(on_event=self._handle_event, watch_dirs=self.watch_dirs)
            self._catch_up()
            self.save_queue()

    def stop(self, timeout: float = 3.0) -> None:
        """Stop watching. Files already being moved are finished; queued ones are dropped."""
        self._stopping.set()  # releases workers still waiting for a download to finish
        self.save_queue()
        observer, self._observer = self._observer, None
        if observer is not None:
            observer.stop()
            observer.join(timeout=timeout)
        with self._lock:
            pool, self._pool = self._pool, None
            self._active.clear()
            self._queued_at.clear()
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    def apply_settings(self) -> None:
        """Use changed settings now, without a restart. May wait for the old watcher: not for a UI thread."""
        was_running = self.running
        if was_running:
            self.stop()
        if self._follow_base:
            self.base_dir = settings.sorted_base_dir.expanduser().resolve()
            self.proposals.base_dir = self.base_dir
        if self._follow_auto:
            self.auto_organize = settings.auto_organize
        self.folders = self._new_folder_index()
        self.resolver = self.planner.destination_resolver = DestinationResolver(self.base_dir, self.folders)
        if was_running:
            self.start()

    def _new_folder_index(self) -> FolderIndex:
        roots = settings.folder_roots if self._folder_roots is None else self._folder_roots
        return FolderIndex(roots, base_dir=self.base_dir, exclude=self.watch_dirs)

    # -- memory between runs -------------------------------------------------------
    def save_queue(self) -> None:
        """Remember what waits for review. Called automatically; call it after a decision made in between."""
        if self._state_file is None or self._observer is None:
            return
        with self._state_lock:
            waiting = [str(p.source_path) for s in (PENDING, APPROVED, FAILED) for p in self.proposals.items(s)]
            with self._lock:
                # Anything still queued counts as not seen yet, in case we never get to it
                seen_until = min([time.time(), *self._queued_at.values()])
                waiting += [str(p) for p in self._active]
            try:
                write_json(self._state_file, {"seen_until": seen_until, "waiting": list(dict.fromkeys(waiting))})
            except OSError as exc:
                logger.warning("Could not save the review queue: %s", exc)

    def _catch_up(self) -> None:
        """
        Queue what the last run left for review, and files that arrived while closed.
        On the very first run nothing is queued: old downloads are only touched on request.
        """
        if self._state_file is None:
            return
        state = read_json_object(self._state_file)
        waiting, seen_until = state.get("waiting"), state.get("seen_until")
        paths = [Path(p) for p in waiting if isinstance(p, str)] if isinstance(waiting, list) else []
        watched = self.watch_dirs
        paths = [p for p in paths if p.parent in watched]
        if isinstance(seen_until, (int, float)):
            paths += [p for p in self._existing_files() if self._arrived_at(p) > seen_until]
        already = {p.source_path for s in (PENDING, APPROVED, FAILED) for p in self.proposals.items(s)}
        for path in dict.fromkeys(paths):
            if path not in already and path.is_file():
                self.submit(path)

    @staticmethod
    def _arrived_at(path: Path) -> float:
        try:
            stat = path.stat()
        except OSError:
            return 0.0
        return max(stat.st_mtime, stat.st_ctime)  # browsers may keep the server's older mtime

    # -- processing --------------------------------------------------------------
    def _handle_event(self, event: "FileEvent") -> None:
        self._notify(self.on_event, event)
        self.submit(event.path)

    def submit(self, path: str | Path) -> None:
        """Process a file in the background. Repeated events for one file are merged."""
        path = Path(path)
        with self._lock:
            if path in self._active:
                self._active[path] = True
                return
            self._active[path] = False
            self._queued_at[path] = time.time()
            if self._pool is None:
                self._pool = ThreadPoolExecutor(self._workers, thread_name_prefix="sortsense")
            self._pool.submit(self._work, path)

    def _work(self, path: Path) -> None:
        stopping = self._stopping
        while True:
            try:
                self.process(path)
            except Exception as exc:  # one bad file must never stop the service
                logger.exception("Processing failed for %s", path)
                self._notify(self.on_skipped, path, f"unexpected error: {exc}")
            with self._lock:
                again = self._active.get(path, False)
                if stopping.is_set():
                    return  # stop() has cleared the queue, and a new run may be using it
                if not again or not path.exists():
                    self._active.pop(path, None)
                    self._queued_at.pop(path, None)
                    break
                self._active[path] = False
        self.save_queue()

    def process(self, path: str | Path, wait: bool = True) -> Proposal | None:
        """
        Handle one file now: move it when the outcome is certain, otherwise leave it
        in ``self.proposals`` for review. Returns None when the file is ignored.
        """
        path = Path(path)
        stopping = self._stopping
        proposal = process_file(path, base_dir=self.base_dir, rule_hook=self._apply_rules, wait=wait,
                                folder_index=self.folders, should_stop=stopping.is_set)
        if stopping.is_set():
            return None
        if proposal is None:
            self._notify(self.on_skipped, path, "unsupported, incomplete or no longer there")
            return None
        if self._was_restored(path):
            self._notify(self.on_skipped, path, "left alone because you undid its move")
            return None
        self.proposals.add(proposal)
        if self.auto_organize and not proposal.needs_review and proposal.destination_dir is not None:
            self.proposals.approve(proposal.id)
            self.proposals.execute_approved([proposal.id])
        self._notify(self.on_result, proposal)
        return proposal

    def _apply_rules(self, document: "NormalizedDocument", analysis: "DocumentAnalysis") -> RuleOutcome | None:
        match = self.matcher.match(document, analysis, self.rules.get_all_rules(include_disabled=False))
        if match.is_conflict:
            return RuleOutcome(warnings=(match.explanation,), needs_review=True)
        rule = match.matched_rule
        if rule is None:
            return None
        if document.extraction_status == "unsupported" and not (
                rule.conditions.extensions or rule.conditions.keywords or rule.conditions.document_types):
            return None  # "organize everything by subject" says nothing about files we cannot read
        resolved = self.resolver.resolve(document, analysis, matched_rule=rule)
        places_files = bool(rule.destination.root or rule.destination.group_by)
        warnings = list(resolved.warnings) if places_files else []
        if not match.certain:
            warnings.append(f"Rule '{rule.rule_name}' matched on a weak classification; please confirm.")
        return RuleOutcome(
            rule=rule,
            destination=resolved.target_directory if places_files else None,
            filename=resolved.target_filename,
            certain=match.certain,
            warnings=tuple(warnings),
            needs_review=places_files and resolved.requires_review,
        )

    # -- user actions --------------------------------------------------------------
    def add_instruction(self, instruction: str, default_destination: str | None = None
                        ) -> tuple[OrganizationRule | None, str | None]:
        """
        Save a plain-language preference as a permanent rule.
        Returns (rule, None), or (None, question) when the sentence is unclear.
        """
        rule, question = self.parser.parse(instruction, default_destination=default_destination)
        if rule is None:
            return None, question
        if rule.destination.root and re.search(r"\b(?:create|make|add)\b.*\b(?:folder|directory)\b", instruction, re.I):
            ok, message = FolderBrowser.ensure_directory(self.resolver.rule_root(rule.destination.root))
            if not ok:
                return None, message
        return self.rules.add_rule(rule), None

    def undo(self, operation_id: str) -> tuple[bool, str]:
        """Put a file back. The watcher will see it reappear, so remember to leave it alone."""
        ok, message = self.executor.undo_operation(operation_id)
        if ok and (record := self.history.get_record(operation_id)):
            restored = Path(record.destination_path)
            try:
                stat = restored.stat()
                with self._lock:
                    self._restored[restored] = (stat.st_size, stat.st_mtime_ns)
            except OSError:
                pass
        return ok, message

    def _was_restored(self, path: Path) -> bool:
        """True for the very file an undo put back; a new download with that name is processed."""
        with self._lock:
            known = self._restored.get(path.parent.resolve() / path.name)
        if known is None:
            return False
        try:
            stat = path.stat()
        except OSError:
            return False
        return known == (stat.st_size, stat.st_mtime_ns)

    def organize_existing(self) -> int:
        """Queue supported files already sitting in the watched folders. Returns how many."""
        files = self._existing_files()
        for path in files:
            self.submit(path)
        return len(files)

    def _existing_files(self) -> list[Path]:
        """Files in the watched folders that could be organized, without those the user put back."""
        undone = {r.destination_path for r in self.history.get_history() if r.status == "undone"}
        found = []
        for directory in self.watch_dirs:
            try:
                entries = sorted(directory.iterdir())
            except OSError:
                continue
            found += [p for p in entries if p.suffix.lower() in SUPPORTED_EXTS | IMAGE_EXTS
                      and not p.name.startswith((".", "~$")) and str(p) not in undone and p.is_file()]
        return found

    @staticmethod
    def _notify(callback, *args) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            logger.exception("Frontend callback failed")
