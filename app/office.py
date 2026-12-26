"""
Text from Word, PowerPoint and Excel files (.docx, .pptx, .xlsx), with the standard library only.

These are ZIP archives of XML. Downloads are untrusted: sizes are capped and documents that
declare a DTD (never written by Office, used for entity-expansion attacks) are refused.
"""
from __future__ import annotations

import re
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree

MAX_PART_BYTES = 30 * 1024 * 1024
MAX_PARTS = 60          # slides or sheets; names and types are settled long before that
MAX_CELLS = 5000


class OfficeError(ValueError):
    pass


class EncryptedOfficeFile(OfficeError):
    pass


def _local(element) -> str:
    return str(element.tag).rpartition("}")[2]


def _xml(archive: zipfile.ZipFile, name: str):
    with archive.open(name) as part:
        data = part.read(MAX_PART_BYTES + 1)
    if len(data) > MAX_PART_BYTES:
        raise OfficeError(f"{name} is too large")
    if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data or data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise OfficeError(f"{name} contains unexpected XML")
    return ElementTree.fromstring(data)


def _paragraphs(root) -> list[str]:
    """One line per paragraph. Word and PowerPoint both use <p> paragraphs with <t> text."""
    lines = []
    for paragraph in root.iter():
        if _local(paragraph) != "p":
            continue
        parts = []
        for node in paragraph.iter():
            kind = _local(node)
            if kind == "t":
                parts.append(node.text or "")
            elif kind in ("tab", "br", "cr"):
                parts.append(" ")
        if text := "".join(parts).strip():
            lines.append(text)
    return lines


def _numbered(names: list[str], pattern: str) -> list[str]:
    found = [(int(m.group(1)), n) for n in names if (m := re.fullmatch(pattern, n))]
    return [n for _, n in sorted(found)][:MAX_PARTS]


def _docx(archive: zipfile.ZipFile, names: list[str]) -> tuple[list[str], int | None]:
    # Letterheads often hold the only mention of the organization, so headers come first
    parts = _numbered(names, r"word/header(\d+)\.xml") + ["word/document.xml"]
    lines: list[str] = []
    for part in parts:
        lines += [ln for ln in _paragraphs(_xml(archive, part)) if part == "word/document.xml" or ln not in lines]
    return lines, None


def _pptx(archive: zipfile.ZipFile, names: list[str]) -> tuple[list[str], int | None]:
    slides = _numbered(names, r"ppt/slides/slide(\d+)\.xml")
    if not slides:
        raise OfficeError("no slides")
    return [ln for s in slides for ln in _paragraphs(_xml(archive, s))], len(slides)


def _xlsx(archive: zipfile.ZipFile, names: list[str]) -> tuple[list[str], int | None]:
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        for item in _xml(archive, "xl/sharedStrings.xml"):
            shared.append("".join(t.text or "" for t in item.iter() if _local(t) == "t"))
    lines, cells = [], 0
    for sheet in _numbered(names, r"xl/worksheets/sheet(\d+)\.xml"):
        for row in _xml(archive, sheet).iter():
            if _local(row) != "row":
                continue
            values = []
            for cell in row:
                raw = "".join(n.text or "" for n in cell.iter() if _local(n) in ("v", "t"))
                if cell.get("t") == "s":
                    raw = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
                if raw.strip():
                    values.append(raw.strip())
            cells += len(values)
            if values:
                lines.append(" ".join(values))
            if cells > MAX_CELLS:
                return lines, None
    return lines, None


_READERS = {"docx": _docx, "pptx": _pptx, "xlsx": _xlsx}
OFFICE_EXTENSIONS = frozenset(_READERS)


def read_office(path: Path) -> tuple[str, int | None, str | None]:
    """Return (text, slide_count, title). Raises OfficeError when the file cannot be read."""
    with path.open("rb") as f:
        if f.read(8) == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":  # Office wraps encrypted files in this format
            raise EncryptedOfficeFile("password-protected, or an old Office format")
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            lines, count = _READERS[path.suffix.lower().lstrip(".")](archive, names)
            title = None
            if "docProps/core.xml" in names:
                try:
                    title = next((n.text for n in _xml(archive, "docProps/core.xml") if _local(n) == "title"), None)
                except (OfficeError, ElementTree.ParseError):
                    pass  # a broken title must not lose the text
    except OfficeError:
        raise
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, NotImplementedError, RuntimeError, OSError, EOFError,
            zlib.error) as exc:
        raise OfficeError(str(exc)) from exc
    return "\n".join(lines), count, title
