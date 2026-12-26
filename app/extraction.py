"""
Facts pulled straight out of document text: dates and issuing organization.

Deterministic regexes only. Nothing is guessed: if a fact is absent, None is returned.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

MONTHS = ("January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December")
_MONTH_NO = {m[:3].lower(): i for i, m in enumerate(MONTHS, 1)}
_MON = r"(?P<mon>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|" \
       r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_YEAR = r"(?P<y>(?:19|20)\d\d)"

_ISO = re.compile(r"(?<!\d)" + _YEAR + r"[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})(?!\d)")
_NUMERIC = re.compile(r"(?<![\d/.-])(?P<a>\d{1,2})[-/.](?P<b>\d{1,2})[-/.](?P<y>(?:19|20)\d\d|\d\d)(?!\d)")
_DAY_MON = re.compile(r"(?<!\d)(?P<d>\d{1,2})(?:st|nd|rd|th)?[\s\-/]*(?:of\s+)?" + _MON + r"\.?[\s,\-/']*" + _YEAR + r"(?!\d)", re.I)
_MON_DAY = re.compile(r"\b" + _MON + r"\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?,?\s+" + _YEAR + r"(?!\d)", re.I)
_MON_YEAR = re.compile(r"\b" + _MON + r"\.?[\s,\-/']*" + _YEAR + r"(?!\d)", re.I)

# Lines whose date describes the document, best first. Due dates and birthdays never do.
_PERIOD_LABEL = re.compile(r"\b(bill(?:ing)? (?:month|period|cycle)|statement (?:period|month|date)|pay (?:period|month)|"
                           r"for the (?:month|period)|month of|salary (?:month|for))\b", re.I)
_DATE_LABEL = re.compile(r"\b(invoice date|bill date|receipt date|date of issue|issue date|issued on|travel date|"
                         r"departure date|order date|dated|date)\b", re.I)
_IGNORE_LABEL = re.compile(r"\b(due|birth|dob|expir\w*|valid|joining|pay by|last date|printed)\b", re.I)


@dataclass(frozen=True)
class DocumentDate:
    year: int
    month: int | None = None
    day: int | None = None

    def iso(self) -> str:
        """'2026-09-12', '2026-09' or '2026' depending on what was found."""
        out = f"{self.year:04d}"
        if self.month:
            out += f"-{self.month:02d}"
            if self.day:
                out += f"-{self.day:02d}"
        return out

    def month_year(self) -> str:
        return f"{MONTHS[self.month - 1]}_{self.year}" if self.month else str(self.year)


def _build(y: int, m: int | None = None, d: int | None = None) -> DocumentDate | None:
    try:
        if m is not None:
            date(y, m, d or 1)
        return DocumentDate(y, m, d) if 1950 <= y <= 2100 else None
    except ValueError:
        return None


def find_date(text: str) -> DocumentDate | None:
    """First full or month-level date in *text*. Ambiguous 03/04/2026 is read day-first."""
    found: list[tuple[int, DocumentDate]] = []
    for pattern in (_ISO, _NUMERIC, _DAY_MON, _MON_DAY, _MON_YEAR):
        for m in pattern.finditer(text):
            g = m.groupdict()
            year = int(g["y"])
            if year < 100:
                year += 2000
            if pattern is _NUMERIC:
                a, b = int(g["a"]), int(g["b"])
                day, month = (b, a) if b > 12 else (a, b)
            else:
                month = _MONTH_NO[g["mon"][:3].lower()] if g.get("mon") else int(g["m"])
                day = int(g["d"]) if g.get("d") else None
            built = _build(year, month, day)
            if built:
                found.append((m.start(), built))
                break
        # keep scanning the other formats: the earliest position wins
    if not found:
        return None
    # On equal position the more specific pattern was appended first
    return min(found, key=lambda item: item[0])[1]


def extract_document_date(text: str) -> DocumentDate | None:
    """The date the document is *about*: billing period, then its own date, then any date near the top."""
    lines = [ln.strip() for ln in text[:6000].splitlines() if ln.strip()]
    for label in (_PERIOD_LABEL, _DATE_LABEL):
        for i, line in enumerate(lines):
            if not label.search(line) or _IGNORE_LABEL.search(line):
                continue
            # PDF tables often put the value on the line after its label
            hit = find_date(line) or (find_date(lines[i + 1]) if len(line) < 30 and i + 1 < len(lines)
                                      and not _IGNORE_LABEL.search(lines[i + 1]) else None)
            if hit:
                return hit
    for line in lines[:25]:
        if not _IGNORE_LABEL.search(line):
            hit = find_date(line)
            if hit:
                return hit
    return None


_PLAIN_YEAR = re.compile(r"(?<![\w/.\-])(20[0-4]\d)(?![\w/\-])")
_YEAR_RANGE = re.compile(r"(?<!\d)(20\d\d)\s*[-/\u2013]\s*(?:20)?(\d\d)(?!\d)(?!\s*[-/]\s*\d)")


def find_year(text: str) -> int | None:
    m = _PLAIN_YEAR.search(text)
    return int(m.group(1)) if m else None


def find_academic_range(text: str) -> str | None:
    """'2025-26' or '2025/2026' -> '2025-2026' (only for consecutive years)."""
    for m in _YEAR_RANGE.finditer(text):
        start, end = int(m.group(1)), 2000 + int(m.group(2))
        if end == start + 1:
            return f"{start}-{end}"
    return None


_ORG_LABEL = re.compile(r"^\s*(?:from|vendor|seller|sold by|supplier|issued by|company|company name|biller|merchant|"
                        r"employer|bank name|airline|hospital|insurer)\s*[:\-]\s*(.+)$", re.I)
_LEGAL_SUFFIX = re.compile(r"[\s,]+(?:pvt|private|ltd|limited|llc|llp|inc|incorporated|corp|corporation|co|gmbh|plc)\b\.?.*$", re.I)
_ORG_HINT = re.compile(r"\b(?:pvt|ltd|limited|llc|llp|inc|corp|corporation|gmbh|plc|bank|university|institute|"
                       r"college|hospital|airlines|technologies|enterprises|services|solutions)\b", re.I)


def extract_organization(text: str) -> str | None:
    """Issuer/vendor name, e.g. 'ACME Labs' from 'ACME Labs Pvt Ltd'."""
    lines = [ln.strip() for ln in text[:4000].splitlines() if ln.strip()]
    candidates = [m.group(1) for ln in lines[:40] if (m := _ORG_LABEL.match(ln))]
    candidates += [ln for ln in lines[:6] if _ORG_HINT.search(ln) and ":" not in ln]
    for raw in candidates:
        name = _LEGAL_SUFFIX.sub("", raw)
        name = re.sub(r"[^\w\s&.\-]", " ", name)
        name = re.sub(r"\s+", " ", name).strip(" .-&")
        if not name or len(name.split()) > 5 or not re.search(r"[^\W\d_]{2}", name) or "@" in raw:
            continue
        if raw.rstrip().endswith((".", ",")) and not _LEGAL_SUFFIX.search(raw):
            continue  # part of a sentence
        if find_date(raw):
            continue
        return name
    return None


_NUMBER = re.compile(r"\b(?:invoice|bill|receipt)\s*(?:no|number|num|#|id)\s*[.:#\-]*\s*([A-Z0-9][A-Z0-9/\-]{0,20})", re.I)


def extract_reference_number(text: str) -> str | None:
    m = _NUMBER.search(text[:4000])
    if not m or not any(c.isdigit() for c in m.group(1)):
        return None
    return m.group(1).replace("/", "-").strip("-")
