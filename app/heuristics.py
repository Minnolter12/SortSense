"""
SortSense deterministic analyzer: the primary engine. Never uses an LLM or the network.

    NormalizedDocument -> deterministic_analyze_document() -> DocumentAnalysis
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from app.analysis_models import DocumentAnalysis
from app.config import settings
from app.doctypes import DocType, classify_type, normalize
from app.extraction import (
    DocumentDate,
    extract_document_date,
    extract_organization,
    extract_reference_number,
    find_academic_range,
    find_year,
)
from app.naming import clean_filename, is_generic_filename
from app.topics import classify_topic, clean_title, detect_subject, suggest_title

if TYPE_CHECKING:
    from app.document import NormalizedDocument

_MAX_CONFIDENCE = 0.92
_AUTO_HINT = 0.70

# Records whose sender helps tell them apart. Utility bills read better without it.
_SENDER_TYPES = {"invoice", "receipt", "bank_statement", "payslip", "insurance", "offer_letter"}
_SEMESTER = re.compile(r"\b(semester\s*[-:]?\s*(?:\d+|[ivx]+)|sem\s*[-:]?\s*\d+|spring|fall)\b", re.I)


def _person_name(text: str) -> str | None:
    """Candidate name at the top of a resume."""
    for line in [ln.strip() for ln in text.splitlines() if ln.strip()][:4]:
        words = line.split()
        if 2 <= len(words) <= 4 and all(re.fullmatch(r"[^\W\d_][^\W\d_.'\-]*\.?", w) for w in words) \
                and normalize(line) not in {"curriculum vitae"} and "resume" not in line.lower():
            return line.title() if line.isupper() else line
    return None


def _academic_year(d: DocumentDate | None, text: str) -> str | None:
    explicit = find_academic_range(text)
    if explicit:
        return explicit
    if d is None:
        return None
    if d.month is None:
        # "Fall 2026" starts 2026-2027, "Spring 2026" ends 2025-2026; a bare year is left as a year.
        if re.search(rf"\bspring\s+{d.year}\b", text, re.I):
            return f"{d.year - 1}-{d.year}"
        if re.search(rf"\b(?:fall|autumn)\s+{d.year}\b", text, re.I):
            return f"{d.year}-{d.year + 1}"
        return str(d.year)
    start = d.year if d.month >= settings.academic_year_start_month else d.year - 1
    return f"{start}-{start + 1}"


# Broad types where the document's own words are a better label ("Income Tax Return", "Prescription").
_SPECIFIC_LABEL_TYPES = {"tax_document", "medical_report", "offer_letter", "letter"}


def _label(t: DocType, matched: tuple[str, ...]) -> str:
    if t.slug in _SPECIFIC_LABEL_TYPES:
        return next((p.title() for p in matched if p in t.strong), t.label)
    return t.label


def _record_name(t: DocType, text: str, org: str | None, d: DocumentDate | None, matched: tuple[str, ...]) -> str:
    """'<sender> <label> <number> <month year>' using only facts found in the document."""
    parts: list[str] = []
    label = _label(t, matched)
    if t.slug == "resume":
        person = _person_name(text)
        return f"{person} Resume" if person else "Resume"
    if t.slug == "invoice" and "tax invoice" in normalize(text[:3000]):
        label = "Tax Invoice"
    elif t.slug == "travel_ticket" and "boarding pass" in normalize(text[:3000]):
        label = "Boarding Pass"
    if t.slug in _SENDER_TYPES and org and normalize(org) not in normalize(label):
        # "HDFC Bank" + "Bank Statement" -> "HDFC Bank Statement"
        if org.split()[-1].lower() == label.split()[0].lower() and len(org.split()) > 1:
            org = " ".join(org.split()[:-1])
        parts.append(org)
    parts.append(label)
    if t.slug == "invoice" and (number := extract_reference_number(text)):
        parts.append(number)
    if d:
        parts.append(d.iso() if t.slug == "travel_ticket" else d.month_year())
    return " ".join(parts)


def _suggest_filename(document: "NormalizedDocument", t: DocType | None, subject: str | None,
                      org: str | None, d: DocumentDate | None, matched: tuple[str, ...] = ()) -> str:
    """Content-based filename; falls back to the original when the content offers nothing."""
    text = document.text
    if t and t.record:
        return clean_filename(_record_name(t, text, org, d, matched), document.file_name)
    title = suggest_title(text, subject)
    if not title and document.title and not is_generic_filename(document.title):
        title = clean_title(document.title)
    if title:
        name = title
        if subject and normalize(subject) not in normalize(title):
            name = f"{subject}_{title}"
        if t and t.slug in ("circular", "meeting_minutes") and d and str(d.year) not in name:
            name = f"{name}_{d.month_year()}"
    elif t:
        name = " ".join(p for p in (subject, _label(t, matched), d.month_year() if d else None) if p)
    else:
        return document.file_name
    return clean_filename(name, document.file_name)


def deterministic_analyze_document(document: "NormalizedDocument") -> DocumentAnalysis:
    """
    Classify, date, attribute and name a document from evidence in its text and filename.

    Confidence is earned from evidence (see ``app/doctypes.py`` and ``app/topics.py``):
    a phrase mentioned in passing stays well under the auto-move threshold, while a
    heading corroborated by typical fields goes above it. Without readable text the
    score is capped at 0.35 so nothing is filed on a filename alone.
    """
    text = document.text or ""
    has_text = document.extraction_status == "ok" and len(text.strip()) >= 20
    result = classify_type(text if has_text else "", document.file_name)
    doc_type, score = result.doc_type, result.score
    evidence: list[str] = []

    topic = classify_topic(text, document.file_name) if has_text else None
    has_topic = bool(topic and topic.subject)
    if doc_type and not doc_type.study and has_topic and score < _AUTO_HINT and topic.confidence > score:
        # e.g. DBMS notes that mention an "invoice" table: the subject is the better explanation
        doc_type, score = None, 0.0

    subject: str | None = None
    if doc_type is None or doc_type.study:
        if has_topic:
            subject = topic.subject
        elif doc_type:
            subject = detect_subject(f"{document.file_name} {text[:4000]}")

    corpus = f"{normalize(Path(document.file_name).stem)} \n{text[:4000]}"
    found = extract_document_date(text) if has_text else None
    if found is None and (year := find_year(corpus)):
        found = DocumentDate(year)

    if score:
        score += (0.05 if subject else 0.0) + (0.05 if found else 0.0)

    if not has_text:
        confidence = min(0.35, score) if doc_type else 0.10
    elif doc_type is None:
        confidence = 0.15
    else:
        confidence = max(0.20, score)
        if result.rival:
            confidence = min(confidence, 0.80)
            evidence.append(f"Also resembles: {result.rival.label}")

    category = doc_type.category if doc_type else "General"
    type_slug = doc_type.slug if doc_type else "Unclassified"
    if subject and has_topic:
        evidence.extend(topic.reasons)
        # A clearly established type (question paper...) keeps its category; otherwise the subject decides.
        if score < _AUTO_HINT:
            category = topic.subject
            type_slug = doc_type.slug if doc_type else "Study Material"
            confidence = topic.confidence
    if doc_type:
        evidence.append(f"Looks like {doc_type.label}: " + (", ".join(result.matched[:5]) or "heading"))
    elif not subject and has_text:
        evidence.append("No subject or document-type evidence found in the extracted text")
    if not has_text:
        evidence.append(f"No usable text extracted (status: {document.extraction_status}); original name kept")

    confidence = round(min(_MAX_CONFIDENCE, confidence), 2)
    organization = extract_organization(text) if has_text else None
    studyish = doc_type.study if doc_type else bool(subject)
    semester = _SEMESTER.search(corpus)

    return DocumentAnalysis(
        document_type=type_slug,
        category=category,
        new_filename=(_suggest_filename(document, doc_type, subject, organization, found, result.matched)
                      if has_text else document.file_name),
        summary=f"[Deterministic Engine] Identified as {type_slug} ({category}) with evidence confidence {confidence:.2f}.",
        confidence=confidence,
        suggested_action="Organize (Deterministic)" if confidence >= _AUTO_HINT else "Review",
        subject=subject,
        organization=organization,
        academic_year=_academic_year(found, corpus) if studyish else None,
        semester=semester.group(1).title() if semester and studyish else None,
        document_date=found.iso() if found else None,
        evidence=evidence,
        source="deterministic",
    )
