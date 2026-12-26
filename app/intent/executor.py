"""
SafeFileExecutor and HistoryManager for SortSense.

Guarantees:
- Deterministic execution of validated plans only.
- Strict path validation and symlink escape prevention before any move.
- Collision safety: never silently overwrites existing files.
- Atomic / safe cross-volume moves.
- Persistent operation journaling and full Undo capability.
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
import threading
from pathlib import Path

from pydantic import TypeAdapter

from app.config import settings
from app.intent.models import (
    OperationRecord,
    OrganizationPlan,
    OrganizationPlanItem,
    PlanItemStatus,
)
from app.intent.path_validator import PathValidator
from app.storage import set_aside_corrupt
from app.naming import clean_filename

logger = logging.getLogger(__name__)

_HISTORY_ADAPTER = TypeAdapter(list[OperationRecord])


def move_without_overwrite(src: Path, target_dir: Path, name: str, suffix: str = "") -> Path:
    """
    Move *src* to target_dir/name, numbering the name when it is taken.

    The target name is claimed atomically before the move, so two files arriving at
    once, or a file created in between, can never overwrite one another.
    """
    stem, ext = Path(name).stem, Path(name).suffix
    counter = 0
    while True:
        target = target_dir / (name if counter == 0 else f"{stem}{suffix}_{counter}{ext}")
        try:
            os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            counter += 1
    try:
        try:
            os.replace(src, target)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            # Different drive: copy fully, then remove the original
            shutil.copy2(src, target)
            if target.stat().st_size != src.stat().st_size:
                raise OSError("copy is incomplete")
            src.unlink()
    except BaseException:
        if src.exists():  # the original is intact, so drop our placeholder or partial copy
            target.unlink(missing_ok=True)
        raise
    return target


class HistoryManager:
    """
    Manages persistent execution history for tracking and undo.
    """

    def __init__(self, history_file: Path | None = None) -> None:
        self.history_file = Path(history_file or settings.history_file).resolve()
        self._lock = threading.RLock()
        self._records: list[OperationRecord] = []
        self.load_history()

    def load_history(self) -> list[OperationRecord]:
        """Load historical records from disk."""
        with self._lock:
            if not self.history_file.exists():
                self._records = []
                return []
            try:
                content = self.history_file.read_text(encoding="utf-8")
                if not content.strip():
                    self._records = []
                    return []
                self._records = _HISTORY_ADAPTER.validate_json(content)
                return list(self._records)
            except Exception as exc:
                logger.error("Could not load history from %s: %s", self.history_file, exc)
                set_aside_corrupt(self.history_file)
                self._records = []
                return []

    def save_history(self) -> None:
        """Atomically persist records to disk."""
        with self._lock:
            self.history_file.parent.mkdir(parents=True, exist_ok=True)
            data = _HISTORY_ADAPTER.dump_json(self._records, indent=2)
            tmp_path = self.history_file.with_suffix(".tmp")
            tmp_path.write_bytes(data)
            tmp_path.replace(self.history_file)

    def record_operation(self, record: OperationRecord) -> None:
        """Append an operation record."""
        with self._lock:
            self._records.insert(0, record)  # newest first
            self.save_history()

    def get_history(self) -> list[OperationRecord]:
        """Return list of historical operations."""
        with self._lock:
            return list(self._records)

    def get_records(self, limit: int = 50) -> list[OperationRecord]:
        """Retrieve recent records."""
        with self._lock:
            return list(self._records[:limit])

    def get_record(self, operation_id: str) -> OperationRecord | None:
        """Find a record by operation ID."""
        with self._lock:
            for r in self._records:
                if r.operation_id == operation_id:
                    return r
            return None

    def update_record(self, updated_record: OperationRecord) -> None:
        """Replace a record in history."""
        with self._lock:
            for i, r in enumerate(self._records):
                if r.operation_id == updated_record.operation_id:
                    self._records[i] = updated_record
                    self.save_history()
                    return


class SafeFileExecutor:
    """
    Deterministic file mover with collision protection, path safety checks, and undo.
    """

    def __init__(self, history_manager: HistoryManager | None = None) -> None:
        self.history = history_manager or HistoryManager()

    def execute_plan_item(
        self,
        item: OrganizationPlanItem,
        mode_name: str = "hybrid",
    ) -> tuple[bool, Path | None, str | None]:
        """
        Execute a single approved plan item safely.
        Returns (success, destination_path, error_message).
        """
        record, err = self._execute(item, mode_name)
        if record is None:
            item.status = PlanItemStatus.FAILED
            item.error_message = err
            return False, None, err
        item.status = PlanItemStatus.EXECUTED
        item.executed_destination = Path(record.destination_path)
        return True, item.executed_destination, None

    def _execute(self, item: OrganizationPlanItem, mode_name: str) -> tuple[OperationRecord | None, str | None]:
        # Resolve the folder but not the file itself: following a link would move its target
        src = item.original_path.parent.resolve() / item.original_path.name
        if src.is_symlink():
            return None, f"Refusing to move a symbolic link: {src}"
        if not src.exists():
            return None, f"Source file does not exist: {src}"
        if not src.is_file():
            return None, f"Not a regular file: {src}"

        val = PathValidator.validate_destination_path(item.proposed_destination)
        if not val.valid:
            return None, f"Unsafe destination path: {'; '.join(val.issues)}"
        target_dir = val.resolved_path

        # An unchanged name is already legal here; anything else is cleaned and keeps its extension
        name = src.name if item.proposed_filename == src.name else clean_filename(item.proposed_filename, src.name)
        if target_dir == src.parent and name == src.name:
            return None, f"'{name}' is already in {target_dir}"

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            return None, f"Could not create target directory '{target_dir}': {exc}"

        try:
            target_file = move_without_overwrite(src, target_dir, name)
        except Exception as exc:
            err = f"Filesystem move failed: {exc}"
            logger.error(err)
            self._record_failure(item, src, target_dir / name, mode_name, err)
            return None, err

        record = OperationRecord(
            original_path=str(src),
            destination_path=str(target_file),
            status="success",
            rule_id=item.matched_rule_id,
            rule_name=item.matched_rule_name,
            mode=mode_name,
            can_undo=True,
        )
        try:
            self.history.record_operation(record)
        except Exception as exc:
            # A move that cannot be undone must not stand
            restored = move_without_overwrite(target_file, src.parent, src.name)
            return None, f"Could not save history, so the file was put back at '{restored}': {exc}"
        logger.info("Moved %s -> %s", src, target_file)
        return record, None

    def _record_failure(self, item, src: Path, target: Path, mode_name: str, err: str) -> None:
        try:
            self.history.record_operation(OperationRecord(
                original_path=str(src), destination_path=str(target), status="failed",
                rule_id=item.matched_rule_id, rule_name=item.matched_rule_name,
                mode=mode_name, can_undo=False, error_message=err))
        except Exception as exc:
            logger.error("Could not record failed operation: %s", exc)

    def execute_move(
        self,
        source_path: Path,
        destination_dir: Path,
        destination_filename: str,
        rule: object | None = None,
        mode_name: str = "manual",
    ) -> OperationRecord:
        """
        Directly execute a collision-safe move for a single file and record history.
        """
        item = OrganizationPlanItem(
            original_path=source_path,
            original_filename=source_path.name,
            detected_document_type="Manual",
            proposed_destination=destination_dir,
            proposed_filename=destination_filename,
            matched_rule_id=getattr(rule, "id", None),
            matched_rule_name=getattr(rule, "rule_name", None),
            confidence=1.0,
            explanation=f"Executed move to '{Path(destination_dir).name}'",
            status=PlanItemStatus.APPROVED,
        )
        record, err = self._execute(item, mode_name)
        if record is None:
            raise RuntimeError(err or "Failed to move file safely")
        return record

    def execute_plan(
        self,
        plan: OrganizationPlan,
        only_approved: bool = True,
    ) -> tuple[int, int, list[str]]:
        """
        Execute items in an OrganizationPlan: the approved ones, or with
        only_approved=False every item that was not rejected or already executed.
        Returns (success_count, fail_count, list_of_errors).
        """
        success_count = 0
        fail_count = 0
        errors: list[str] = []
        done = (PlanItemStatus.REJECTED, PlanItemStatus.EXECUTED, PlanItemStatus.UNDONE)

        for item in plan.items:
            if item.status in done or (only_approved and item.status != PlanItemStatus.APPROVED):
                continue

            success, dest, err = self.execute_plan_item(item, mode_name=plan.mode.value)
            if success:
                success_count += 1
            else:
                fail_count += 1
                if err:
                    errors.append(err)

        return success_count, fail_count, errors

    def undo_operation(self, operation_id: str) -> tuple[bool, str]:
        """
        Reverse a previously executed file operation.
        """
        record = self.history.get_record(operation_id)
        if not record:
            return False, f"Operation '{operation_id}' not found in history."

        if not record.can_undo or record.status != "success":
            return False, f"Operation '{operation_id}' cannot be reversed (status={record.status})."

        current_path = Path(record.destination_path).resolve()
        orig_path = Path(record.original_path).resolve()

        if not current_path.exists():
            return False, f"File at destination no longer exists: {current_path}"

        # Ensure original directory exists
        try:
            orig_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            return False, f"Could not restore original parent directory '{orig_path.parent}': {exc}"

        try:
            restore_target = move_without_overwrite(current_path, orig_path.parent, orig_path.name, "_restored")
            logger.info("Undone: %s -> %s", current_path, restore_target)
        except Exception as exc:
            return False, f"Failed to restore file to original path: {exc}"

        # Update record state
        updated = OperationRecord(
            operation_id=record.operation_id,
            timestamp=record.timestamp,
            original_path=record.original_path,
            destination_path=str(restore_target),
            status="undone",
            rule_id=record.rule_id,
            rule_name=record.rule_name,
            mode=record.mode,
            can_undo=False,
            error_message="Reversed by user",
        )
        try:
            self.history.update_record(updated)
        except Exception as exc:
            logger.error("File restored, but history could not be saved: %s", exc)

        return True, f"Successfully restored to '{restore_target}'."
