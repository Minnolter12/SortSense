"""
DestinationResolver for SortSense.

Enforces destination resolution priority:
1. Explicit destination selected for the current operation.
2. Matching saved user rule.
3. A fitting folder that already exists, then the suggested category.
4. Existing default category.
5. Human review if no reliable destination is available.

Supports AI-Directed (Mode A), Manual Destination (Mode B), and Hybrid (Mode C).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

from app.config import settings
from app.intent.models import OrganizationMode, OrganizationRule
from app.doctypes import BY_SLUG
from app.extraction import MONTHS
from app.folder_index import fold_name
from app.naming import choose_filename, clean_filename, clean_folder_name

if TYPE_CHECKING:
    from app.analysis_models import DocumentAnalysis
    from app.document import NormalizedDocument
    from app.folder_index import FolderIndex

logger = logging.getLogger(__name__)

# Fallback default category mappings (matches organizer.py)
_DEFAULT_CATEGORY_FOLDERS = {
    "invoice": "Invoices",
    "receipt": "Receipts",
    "resume": "Resumes",
    "academic": "Academic",
    "report": "Reports",
    "notes": "Notes",
    "contract": "Contracts",
    "presentation": "Presentations",
    "general": "General",
}


@dataclass
class ResolvedDestination:
    """Outcome of destination resolution."""
    root_folder: Path
    subfolder_path: Path
    target_directory: Path
    target_filename: str
    priority_tier: int  # 1 (highest) to 5 (fallback review)
    explanation: str
    requires_review: bool = False
    warnings: list[str] = field(default_factory=list)


class DestinationResolver:
    """
    Resolves the final target folder and filename for a document.
    """

    def __init__(self, base_sorted_dir: Path | None = None, folder_index: "FolderIndex | None" = None) -> None:
        self.base_sorted_dir = Path(base_sorted_dir or settings.sorted_base_dir).resolve()
        self.folder_index = folder_index

    def resolve(
        self,
        document: "NormalizedDocument",
        analysis: "DocumentAnalysis",
        mode: OrganizationMode = OrganizationMode.HYBRID,
        manual_destination_root: Path | None = None,
        matched_rule: OrganizationRule | None = None,
        custom_subfolders: Sequence[str] | None = None,
    ) -> ResolvedDestination:
        """
        Resolve destination path and filename according to mode and priority tiers.
        """
        warnings: list[str] = []
        root: Path | None = None
        subfolders: list[str] = []
        priority_tier = 5
        explanation = ""
        requires_review = False
        existing = False  # an existing folder is used as it is, without inventing subfolders

        # --- Priority 1: Explicit destination selected for current operation ---
        if manual_destination_root and mode in (OrganizationMode.MANUAL_DESTINATION, OrganizationMode.HYBRID):
            root = manual_destination_root.expanduser().resolve()
            priority_tier = 1
            if mode == OrganizationMode.MANUAL_DESTINATION:
                explanation = f"Manual destination mode: routed directly to '{root.name}'."
            else:
                explanation = f"Manual destination root selected: '{root.name}'."

        # --- Priority 2: Matching saved user rule ---
        elif matched_rule and matched_rule.destination.root:
            root = self.rule_root(matched_rule.destination.root)
            priority_tier = 2
            explanation = f"Applied destination root from rule '{matched_rule.rule_name}': '{root.name}'."

        # --- Priority 2b: the rule only describes a folder structure ---
        elif matched_rule and matched_rule.destination.group_by:
            root = self.base_sorted_dir
            priority_tier = 2
            explanation = f"Applied folder structure from rule '{matched_rule.rule_name}'."

        # --- Priority 3a: a folder the user already has ---
        elif self.folder_index and (match := self.folder_index.match(document, analysis)):
            root = match.path
            existing = True
            priority_tier = 3
            explanation = match.reason + "."
            if match.ambiguous:
                requires_review = True
                warnings.append("Several folders fit equally well: "
                                + ", ".join(str(p) for p in (match.path, *match.alternatives)))

        # --- Priority 3b: suggested category ---
        elif analysis.category and analysis.category.strip():
            cat = clean_folder_name(analysis.category, "General")
            root = self.base_sorted_dir / cat
            priority_tier = 3
            explanation = f"Suggested category destination: '{cat}'."
            if cat == "General":
                requires_review = True
                warnings.append("The content was not recognized; please check the destination.")

        # --- Priority 4: Existing default category ---
        elif analysis.document_type:
            doc_type_lower = analysis.document_type.lower()
            matched_cat = "General"
            for k, folder in _DEFAULT_CATEGORY_FOLDERS.items():
                if k in doc_type_lower:
                    matched_cat = folder
                    break
            root = self.base_sorted_dir / matched_cat
            priority_tier = 4
            explanation = f"Mapped to default category folder: '{matched_cat}'."

        # --- Priority 5: Fallback to review ---
        else:
            root = self.base_sorted_dir / "Unsorted"
            priority_tier = 5
            requires_review = True
            explanation = "No reliable destination identified. Human review required."

        # Determine subfolder grouping
        if custom_subfolders:
            subfolders.extend(custom_subfolders)
        elif matched_rule and matched_rule.destination.group_by:
            for group_field in matched_rule.destination.group_by:
                val = self._extract_group_value(group_field, analysis, document)
                if val:
                    subfolders.append(val)
                elif group_field == "category":
                    # Without a category a <Category>/... structure has no first level
                    requires_review = True
                    warnings.append("No category could be determined for this file.")
                else:
                    warnings.append(f"No {group_field.replace('_', ' ')} found; that folder level was skipped.")
        elif (not existing and mode in (OrganizationMode.AI_DIRECTED, OrganizationMode.HYBRID) and analysis.subject
              and not (matched_rule and matched_rule.destination.root)
              and fold_name(analysis.subject) != fold_name(root.name)):
            # Suggest subject subfolder if available
            subfolders.append(analysis.subject)

        target_dir = root
        for sf in subfolders:
            target_dir = _child(target_dir, sf)

        # Determine target filename
        target_filename = self._resolve_filename(document, analysis, matched_rule)

        # Calculate relative subfolder path
        try:
            rel_subpath = target_dir.relative_to(root)
        except ValueError:
            rel_subpath = Path()

        return ResolvedDestination(
            root_folder=root,
            subfolder_path=rel_subpath,
            target_directory=target_dir,
            target_filename=target_filename,
            priority_tier=priority_tier,
            explanation=explanation,
            requires_review=requires_review,
            warnings=warnings,
        )

    def rule_root(self, raw: str) -> Path:
        """
        Folder a rule names: an absolute path as given, otherwise a folder the user
        already has under that name, otherwise a new one in the sorted directory.
        """
        raw = raw.strip()
        path = Path(raw).expanduser()
        if path.is_absolute():
            return path.resolve()
        parts = [c for p in re.split(r"[/\\]", raw) if (c := clean_folder_name(p))] or ["Unsorted"]
        first = self.folder_index.find_by_name(parts[0]) if self.folder_index else None
        root = first or _child(self.base_sorted_dir, parts[0])
        for part in parts[1:]:
            root = _child(root, part)
        return root

    def _extract_group_value(
        self,
        group_field: str,
        analysis: "DocumentAnalysis",
        document: "NormalizedDocument",
    ) -> str | None:
        """Folder name for one level of a rule's structure, or None when the document does not say."""
        if group_field.startswith("="):
            return group_field[1:]
        gf = group_field.lower().strip()
        date = re.match(r"(\d{4})(?:-(\d{2}))?", analysis.document_date or "")
        if gf == "subject":
            return analysis.subject
        if gf == "year":
            return date.group(1) if date else analysis.academic_year
        if gf == "academic_year":
            return analysis.academic_year or (date.group(1) if date else None)
        if gf == "month":
            return f"{date.group(2)} {MONTHS[int(date.group(2)) - 1]}" if date and date.group(2) else None
        if gf == "semester":
            return analysis.semester
        if gf in ("type", "document_type"):
            if analysis.document_type in ("Unclassified", ""):
                return None
            known = BY_SLUG.get(analysis.document_type)
            return known.label if known else analysis.document_type.replace("_", " ")
        if gf in ("company", "organization"):
            return analysis.organization
        if gf == "extension":
            return document.extension.upper() or None
        if gf == "category":
            return analysis.category if analysis.category.strip().lower() not in ("", "general") else None
        return None

    def _resolve_filename(
        self,
        document: "NormalizedDocument",
        analysis: "DocumentAnalysis",
        matched_rule: OrganizationRule | None,
    ) -> str:
        """Final filename: the rule's pattern or wish first, then the standard rename policy."""
        original = document.file_name
        if matched_rule and matched_rule.keep_original_name:
            return original
        if matched_rule and matched_rule.rename and matched_rule.rename_pattern:
            return self._from_pattern(matched_rule.rename_pattern, document, analysis)
        if document.extraction_status not in ("ok", "empty"):
            return original
        return choose_filename(original, analysis.new_filename, force=bool(matched_rule and matched_rule.rename))

    def _from_pattern(self, pattern: str, document: "NormalizedDocument", analysis: "DocumentAnalysis") -> str:
        """Fill {fields}. Unknown or missing ones are left out rather than guessed."""
        def value(m: re.Match[str]) -> str:
            key = m.group(1).strip().lower()
            if key == "original":
                return Path(document.file_name).stem
            if key == "title":
                return Path(analysis.new_filename).stem
            if key == "date":
                return analysis.document_date or ""
            return self._extract_group_value(key, analysis, document) or ""

        filled = re.sub(r"\{([^{}]*)\}", value, pattern)
        filled = re.sub(r"([_\-\s])[_\-\s]+", r"\1", filled).strip("_- .")
        return clean_filename(filled, document.file_name)


def _child(parent: Path, name: str) -> Path:
    """parent/name, reusing a subfolder that differs only in case, spacing or plural."""
    safe = clean_folder_name(name, "General")
    if (parent / safe).is_dir():
        return parent / safe
    try:
        wanted = fold_name(safe)
        for entry in sorted(parent.iterdir()):
            if wanted and entry.is_dir() and fold_name(entry.name) == wanted:
                return entry
    except OSError:
        pass
    return parent / safe
