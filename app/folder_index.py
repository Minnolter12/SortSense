"""
Live index of the user's existing folders, and matching documents to them.

Folders are re-read from disk whenever the cached listing is older than a second, so
a folder created a moment ago is used for the next download: no restart, no
background thread and no missed filesystem events. The pipeline waits longer than
that for a download to finish, so the listing is always newer than the file's arrival.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from app.doctypes import BY_SLUG, CATEGORY_ALIASES, normalize
from app.topics import SUBJECT_ALIASES

if TYPE_CHECKING:
    from app.analysis_models import DocumentAnalysis
    from app.document import NormalizedDocument

logger = logging.getLogger(__name__)

_SKIP_DIRS = {"node_modules", "__pycache__", "venv", "env", "site-packages", "appdata", "application data",
              "$recycle.bin", "system volume information", "library", "windows", "program files"}
# A folder holding one of these is a project checkout, not a place for documents.
_PROJECT_MARKERS = {".git", "node_modules", "pyvenv.cfg", "package.json", "pyproject.toml", ".svn"}

# Too vague to match on document content, and harmless as a parent folder.
_GENERIC_FOLDERS = {"document", "download", "desktop", "new folder", "folder", "file", "misc", "miscellaneou", "other",
                    "stuff", "work", "home", "house", "personal", "private", "archive", "old", "new", "backup", "data", "image",
                    "picture", "photo", "video", "music", "temp", "unsorted", "sorted", "general", "important", "pdf", "text",
                    "office", "family", "project", "report", "note", "paper", "book", "form", "letter", "class", "my"}
_STOP = {"my", "the", "and", "of", "all", "for", "a", "an"}
_YEAR = re.compile(r"^(?:19|20)\d\d$")


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def fold_name(name: str) -> tuple[str, ...]:
    """Comparable tokens of a name: 'My Electricity_Bills' -> ('electricity', 'bill')."""
    return tuple(_singular(w) for w in normalize(name).split() if w not in _STOP)


def _split_years(tokens: tuple[str, ...]) -> tuple[tuple[str, ...], set[str]]:
    """Separate year tokens and drop ordering prefixes such as '01 Invoices'."""
    return tuple(t for t in tokens if not t.isdigit()), {t for t in tokens if _YEAR.match(t)}


_SUBJECT_KEYS = {subj: {fold_name(a) for a in (subj, *names)} for subj, names in SUBJECT_ALIASES.items()}
_CATEGORY_KEYS = {cat: {fold_name(a) for a in (cat, *names)} for cat, names in CATEGORY_ALIASES.items()}
_ALL_CATEGORY_KEYS = set().union(*_CATEGORY_KEYS.values())


@dataclass(frozen=True)
class IndexedFolder:
    path: Path
    root: Path
    depth: int                                   # 1 = directly inside a root
    tokens: tuple[str, ...]                      # name without years
    years: frozenset[str]
    ancestors: tuple[tuple[str, ...], ...]       # folded names between root and this folder


@dataclass(frozen=True)
class FolderMatch:
    path: Path
    confidence: float
    reason: str
    alternatives: tuple[Path, ...] = field(default=())   # equally good folders: the user must choose

    @property
    def ambiguous(self) -> bool:
        return bool(self.alternatives)


class FolderIndex:
    def __init__(self, roots: Iterable[Path], base_dir: Path | None = None, exclude: Iterable[Path] = (),
                 max_depth: int = 4, max_folders: int = 5000, ttl: float = 1.0) -> None:
        self.base_dir = Path(base_dir).expanduser().resolve() if base_dir else None
        self._roots: list[Path] = []
        for root in ([self.base_dir] if self.base_dir else []) + [Path(r).expanduser().resolve() for r in roots]:
            if root not in self._roots:
                self._roots.append(root)
        self._exclude: set[Path] = set()
        self.set_exclude(exclude)
        self._max_depth, self._max_folders, self._ttl = max_depth, max_folders, ttl
        self._lock = threading.Lock()
        self._folders: list[IndexedFolder] = []
        self._scanned_at: float | None = None

    def set_exclude(self, paths: Iterable[Path]) -> None:
        """Folders never offered as destinations: the watched folders themselves."""
        self._exclude = {Path(p).expanduser().resolve() for p in paths}

    # -- discovery -----------------------------------------------------------
    def folders(self, refresh: bool = False) -> list[IndexedFolder]:
        """Current folders, re-read from disk when the cached listing is stale."""
        with self._lock:
            now = time.monotonic()
            if refresh or self._scanned_at is None or now - self._scanned_at >= self._ttl:
                self._folders = self._scan()
                self._scanned_at = now
            return list(self._folders)

    def _scan(self) -> list[IndexedFolder]:
        found: list[IndexedFolder] = []
        seen: set[Path] = set(self._roots) | self._exclude
        level = [(root, root, 0, ()) for root in self._roots]
        while level and len(found) < self._max_folders:  # breadth first: the cap drops the deepest folders
            following = []
            for directory, root, depth, ancestors in level:
                try:
                    with os.scandir(directory) as entries:
                        children = sorted(entries, key=lambda e: e.name)
                except OSError:
                    continue
                if depth and any(c.name in _PROJECT_MARKERS for c in children):
                    found = [f for f in found if f.path != directory]
                    continue
                for child in children:
                    try:
                        if not child.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    path = Path(child.path)
                    if child.name.startswith((".", "$")) or child.name.lower() in _SKIP_DIRS or path in seen:
                        continue
                    seen.add(path)
                    tokens, years = _split_years(fold_name(child.name))
                    found.append(IndexedFolder(path, root, depth + 1, tokens, frozenset(years), ancestors))
                    if depth + 1 < self._max_depth:
                        following.append((path, root, depth + 1, (*ancestors, fold_name(child.name))))
            level = following
        if len(found) >= self._max_folders:
            logger.warning("Folder index capped at %d folders; deeper folders are ignored", self._max_folders)
        return found[: self._max_folders]

    def find_by_name(self, name: str) -> Path | None:
        """A top-level folder the user already calls *name* (case, spaces/underscores and plurals ignored)."""
        wanted = fold_name(name)
        hits = [f for f in self.folders() if f.depth == 1 and wanted and fold_name(f.path.name) == wanted]
        # roots are ordered: the sorted directory first, then the user's other places
        hits.sort(key=lambda f: (self._roots.index(f.root), f.path.name.lower() != name.lower()))
        return hits[0].path if hits else None

    # -- matching ------------------------------------------------------------
    def match(self, document: "NormalizedDocument", analysis: "DocumentAnalysis") -> FolderMatch | None:
        """Best existing folder for a document, or None. Ties are reported, never guessed."""
        profile = _Profile(document, analysis)
        scored = []
        for folder in self.folders():
            if folder.tokens and (hit := profile.score(folder)):
                scored.append((hit[0], hit[1], hit[2], folder))
        if not scored:
            return None

        def preference(item):
            folder = item[3]
            in_base = self.base_dir is not None and folder.root == self.base_dir
            return item[0], in_base, -folder.depth

        scored.sort(key=preference, reverse=True)
        _, confidence, reason, best = scored[0]
        ties = [s[3] for s in scored[1:] if preference(s) == preference(scored[0])]
        path = best.path
        if not ties and profile.year:
            # Follow the user's own year subfolders when the right one already exists
            path = next((f.path for f in self.folders() if f.path.parent == best.path
                         and not f.tokens and f.years == {profile.year}), path)
        return FolderMatch(path, confidence, reason, tuple(t.path for t in ties))


class _Profile:
    """Everything known about one document, in the same folded vocabulary as folder names."""

    def __init__(self, document: "NormalizedDocument", analysis: "DocumentAnalysis") -> None:
        self.confidence = analysis.confidence
        self.known = analysis.category.strip().lower() not in ("", "general") and analysis.confidence >= 0.35
        doc_type = BY_SLUG.get(normalize(analysis.document_type).replace(" ", "_"))
        study = doc_type.study if doc_type else bool(analysis.subject)
        self.subject = analysis.subject if self.known and study else None
        self.subject_keys = _SUBJECT_KEYS.get(self.subject, {fold_name(self.subject)}) if self.subject else set()
        self.type_keys, self.category_keys = set(), set()
        if self.known:
            self.type_keys = {fold_name(a) for a in (doc_type.label, *doc_type.aliases)} if doc_type \
                else {fold_name(analysis.document_type)}
            broad = doc_type.category if doc_type else "Education" if study else analysis.category
            self.category_keys = _CATEGORY_KEYS.get(broad, set()) | {fold_name(analysis.category)}
        self.org = fold_name(analysis.organization or "")
        date = re.match(r"\d{4}", analysis.document_date or "")
        self.year = date.group(0) if date else None
        lines = [ln for ln in document.text.splitlines() if ln.strip()]
        self.heading = self._pad(" ".join(lines[:3]) + " " + (document.title or "") + " " + document.file_name)
        self.body = self._pad(document.text[:100_000])

    @staticmethod
    def _pad(text: str) -> str:
        return " " + " ".join(fold_name(text)) + " "

    def _mentions(self, tokens: Iterable[str]) -> bool:
        return all(f" {t} " in self.body or f" {t} " in self.heading for t in tokens)

    def _alias_hit(self, tokens: tuple[str, ...], keys: set[tuple[str, ...]]) -> bool:
        for key in keys:
            if not key:
                continue
            if set(tokens) == set(key):
                return True
            # 'BSES Electricity Bills': extra words must be true of this document
            if set(key) < set(tokens) and self._mentions(set(tokens) - set(key)):
                return True
            a, b = " ".join(tokens), " ".join(key)
            if min(len(a), len(b)) >= 7 and a[0] == b[0] and SequenceMatcher(None, a, b).ratio() >= 0.92:
                return True  # typo in the folder name
        return False

    def _content_confidence(self, tokens: tuple[str, ...]) -> float:
        """How strongly the document itself talks about the folder's name."""
        phrase = " ".join(tokens)
        if phrase in _GENERIC_FOLDERS or all(t in _GENERIC_FOLDERS for t in tokens) or len(phrase) < 4:
            return 0.0
        in_heading = f" {phrase} " in self.heading
        count = self.body.count(f" {phrase} ")
        if len(tokens) > 1:
            return 0.90 if in_heading else 0.86 if count >= 2 else 0.70 if count else 0.0
        return 0.88 if in_heading and count >= 2 else 0.70 if in_heading or count >= 3 else 0.0

    def score(self, folder: IndexedFolder) -> tuple[int, float, str] | None:
        """(rank, confidence, reason) or None. Rank orders folders; confidence decides auto vs review."""
        tokens, name = folder.tokens, folder.path.name
        if folder.years and self.year not in folder.years:
            return None  # 'Invoices 2025' is not for a 2026 invoice
        content = self._content_confidence(tokens)
        if self._alias_hit(tokens, self.subject_keys):
            rank, conf, why = 100, max(self.confidence, content), f"holds {self.subject}"
        elif self._alias_hit(tokens, self.type_keys):
            rank, conf, why = 98, max(self.confidence, content), "is for this type of document"
        elif len(tokens) > 1 and self.org and set(tokens) == set(self.org):
            rank, conf, why = 90, max(self.confidence, content), "matches the sender"
        elif tokens in self.category_keys:
            rank, conf, why = 80, self.confidence, "covers this category"
        elif content and (len(tokens) > 1 or self.confidence < 0.85):
            # A lone word must not pull a confidently classified document somewhere else
            rank, conf, why = 70 if len(tokens) > 1 else 60, content, "is named in the document"
        else:
            return None
        if folder.years:
            rank += 3

        for ancestor in folder.ancestors:
            words, years = _split_years(ancestor)
            if years and self.year not in years:
                return None
            other_subject = any(words in keys for subj, keys in _SUBJECT_KEYS.items() if subj != self.subject)
            if self._alias_hit(words, self.subject_keys | self.type_keys | self.category_keys):
                rank += 3
            elif other_subject:
                return None  # 'OOPS/Assignments' is not for a DBMS assignment
            elif words and words not in _ALL_CATEGORY_KEYS and not set(words) <= _GENERIC_FOLDERS:
                if self._mentions(words):
                    rank += 3
                else:
                    # e.g. 'Client B/Invoices' - nothing says this document belongs to Client B
                    rank, conf = rank - 5, min(conf, 0.80)
        return rank, round(conf, 2), f"Existing folder '{name}' {why}"
