"""
RuleMatcher for SortSense.

Evaluates NormalizedDocument and DocumentAnalysis against active organization rules.
Supports:
- Document type matching (case-insensitive substring / word boundaries).
- Keyword matching against summary, filename, and extracted text.
- Subject & topic matching.
- Academic year & semester matching (with configurable academic year boundaries).
- Extension filtering.
- Conflict detection when multiple conflicting rules match.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Sequence

from app.doctypes import contains_phrase, normalize
from app.topics import SUBJECT_ALIASES
from app.intent.models import AcademicYearConfig, OrganizationRule, RuleCondition

if TYPE_CHECKING:
    from app.analysis_models import DocumentAnalysis
    from app.document import NormalizedDocument


@dataclass
class MatchResult:
    """Outcome of evaluating document against rules."""
    matched_rule: OrganizationRule | None
    conflicting_rules: list[OrganizationRule] = field(default_factory=list)
    score: float = 0.0
    explanation: str = ""
    is_conflict: bool = False
    certain: bool = True   # False when the match rests on a low-confidence classification


# How much text rules look at. Generous, because a rule is an explicit request.
_RULE_TEXT_CHARS = 200_000
_WEAK_CLASSIFICATION = 0.50


def _mentions(normalized_text: str, term: str) -> bool:
    """Whole-word match that also accepts a plural 's' ('prescription' ~ 'Prescriptions')."""
    words = normalize(term)
    return bool(words) and (contains_phrase(normalized_text, words) or contains_phrase(normalized_text, words + "s"))


class RuleMatcher:
    """
    Evaluates documents against saved rules deterministically.
    """

    def __init__(self, academic_config: AcademicYearConfig | None = None) -> None:
        self.academic_config = academic_config or AcademicYearConfig()

    def _matches_condition(
        self,
        document: "NormalizedDocument",
        analysis: "DocumentAnalysis",
        condition: RuleCondition,
    ) -> tuple[bool, float, list[str]]:
        """
        Evaluate single condition against document and analysis.
        Returns (matches, score, match_reasons). Every condition that is set must hold;
        within one condition any listed value is enough.
        """
        text = normalize(document.text[:_RULE_TEXT_CHARS])
        file_name = normalize(document.file_name)
        summary = normalize(analysis.summary)
        reasons: list[str] = []
        score = 0.0

        # 1. Extension check
        if condition.extensions:
            doc_ext = document.extension.lower()
            allowed = [e.lstrip(".").lower() for e in condition.extensions]
            if doc_ext not in allowed:
                return False, 0.0, []
            score += 1.0
            reasons.append(f"extension '{doc_ext}' matched")

        # 2. Confidence check
        if condition.min_confidence > 0.0:
            if analysis.confidence < condition.min_confidence:
                return False, 0.0, []
            score += 0.5

        # 3. Document type check
        if condition.document_types:
            doc_type = normalize(analysis.document_type)
            heading = normalize(" ".join([ln for ln in document.text[:2000].splitlines() if ln.strip()][:3]))
            for dt in condition.document_types:
                wanted = normalize(dt)
                if wanted and wanted in doc_type:
                    reasons.append(f"document type '{dt}' matched '{analysis.document_type}'")
                    score += 3.0
                    break
            else:
                for dt in condition.document_types:
                    if _mentions(file_name, dt) or _mentions(heading, dt):
                        reasons.append(f"document type keyword '{dt}' found in filename or heading")
                        score += 2.0
                        break
                else:
                    return False, 0.0, []

        # 4. Subject check
        if condition.subjects:
            extracted = normalize(analysis.subject or "")
            for subject in condition.subjects:
                if extracted and any(normalize(n) == extracted for n in _names_of(subject)):
                    score += 3.0
                    reasons.append(f"subject '{subject}' matched extracted subject '{analysis.subject}'")
                    break
            else:
                for subject in condition.subjects:
                    if any(contains_phrase(hay, normalize(n)) for n in _names_of(subject)
                           for hay in (summary, file_name, text)):
                        score += 2.0
                        reasons.append(f"subject '{subject}' found in document text/summary")
                        break
                else:
                    return False, 0.0, []

        # 5. Academic year check
        if condition.academic_year:
            target_year = condition.academic_year.strip()
            single_year = re.fullmatch(r"\d{4}", target_year)
            year_matched = False
            if single_year and analysis.document_date and not analysis.academic_year:
                # "invoices from 2025": the document's own calendar year decides, not the
                # academic year around it, nor a stray "2025" elsewhere in the text.
                if analysis.document_date.startswith(target_year):
                    year_matched = True
                    score += 2.5
                    reasons.append(f"year '{target_year}' matched document date '{analysis.document_date}'")
            elif self.academic_config.matches(val := analysis.academic_year or analysis.document_date or "", target_year):
                year_matched = True
                score += 2.5
                reasons.append(f"academic year '{target_year}' matched '{val}'")
            elif not (analysis.document_date and single_year):
                # No reliable date was extracted: check if the year appears in text/filename
                mentioned = re.compile(rf"(?<!\d){re.escape(target_year)}(?!\d)")
                if mentioned.search(document.file_name) or mentioned.search(analysis.summary):
                    year_matched = True
                    score += 2.0
                    reasons.append(f"academic year '{target_year}' found in filename/summary")
                elif mentioned.search(document.text[:4000]):
                    year_matched = True
                    score += 1.5
                    reasons.append(f"academic year '{target_year}' found in content")

            if not year_matched:
                return False, 0.0, []

        # 6. Semester check
        if condition.semester:
            sem_target = condition.semester.lower().strip()
            extracted_sem = (analysis.semester or "").lower()
            if extracted_sem and sem_target in extracted_sem:
                score += 2.0
                reasons.append(f"semester '{condition.semester}' matched")
            elif sem_target in document.file_name.lower() or sem_target in analysis.summary.lower():
                score += 1.5
                reasons.append(f"semester '{condition.semester}' found in filename/summary")
            elif sem_target in document.text[:3000].lower():
                score += 1.0
                reasons.append(f"semester '{condition.semester}' found in content")
            else:
                return False, 0.0, []

        # 7. Keyword check
        if condition.keywords:
            raw_name = document.file_name.lower()
            for kw in condition.keywords:
                # Keywords starting with punctuation ('-wa0') describe filename shapes, not words
                shape = kw[:1] and not kw[:1].isalnum() and kw.lower() in raw_name
                if shape or any(_mentions(hay, kw) for hay in (file_name, text, summary)):
                    score += 1.5
                    reasons.append(f"keyword '{kw}' matched")
                    break
            else:
                return False, 0.0, []

        # A rule without conditions is the user's default for everything; any specific rule beats it
        if not reasons:
            reasons.append("applies to every file")
        return True, score, reasons

    def match(
        self,
        document: "NormalizedDocument",
        analysis: "DocumentAnalysis",
        rules: Sequence[OrganizationRule],
    ) -> MatchResult:
        """
        Evaluate document and analysis against a list of rules.
        Handles conflict detection if multiple conflicting rules match.
        """
        active_rules = [r for r in rules if r.enabled]
        if not active_rules:
            return MatchResult(matched_rule=None, explanation="No active rules defined.")

        matches: list[tuple[OrganizationRule, float, list[str]]] = []

        for rule in active_rules:
            matched, score, reasons = self._matches_condition(document, analysis, rule.conditions)
            if matched:
                # Add priority weight
                total_score = score + float(rule.priority)
                matches.append((rule, total_score, reasons))

        if not matches:
            return MatchResult(matched_rule=None, explanation="Document did not match any active rule.")

        # Priority first, then the more specific match
        matches.sort(key=lambda m: (m[0].priority, m[1]), reverse=True)
        top_rule, top_score, top_reasons = matches[0]

        # Two rules conflict only when they are equally important, about equally specific,
        # and would do different things.
        conflicts = [top_rule]
        for rule, score, _ in matches[1:]:
            differs = _effect(rule) != _effect(top_rule)
            if differs and rule.priority == top_rule.priority and abs(score - top_score) < 0.5:
                conflicts.append(rule)

        if len(conflicts) > 1:
            conflict_names = [f"'{r.rule_name}'" for r in conflicts]
            return MatchResult(
                matched_rule=None,
                conflicting_rules=conflicts,
                score=top_score,
                is_conflict=True,
                explanation=f"Conflicting rules detected: {', '.join(conflict_names)}. Requires resolution.",
            )

        explanation = f"Matched rule '{top_rule.rule_name}': {', '.join(top_reasons)}."
        return MatchResult(
            matched_rule=top_rule,
            score=top_score,
            explanation=explanation,
            is_conflict=False,
            certain=not (any(r.startswith("document type '") for r in top_reasons)
                         and analysis.confidence < _WEAK_CLASSIFICATION),
        )


def _names_of(subject: str) -> tuple[str, ...]:
    """A subject and everything else it is called ('Databases' -> DBMS, SQL...)."""
    wanted = normalize(subject)
    for name, aliases in SUBJECT_ALIASES.items():
        if wanted == normalize(name) or wanted in aliases:
            # Two-letter abbreviations are ordinary words in running text
            return (subject, name, *(a for a in aliases if len(a) > 2))
    return (subject,)


def _effect(rule: OrganizationRule) -> tuple:
    return (rule.destination.root, tuple(rule.destination.group_by), rule.rename, rule.rename_pattern,
            rule.keep_original_name)
