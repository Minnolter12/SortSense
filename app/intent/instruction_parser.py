"""
Natural-language instruction parser for SortSense.

Turns "Put all electricity bills in Utilities/Power by year" into a structured
OrganizationRule using patterns and the shared document-type vocabulary. No LLM is
needed. When optional AI is enabled it is asked only about sentences these patterns
cannot interpret.

An instruction is read in steps, each removing the part it understood:
rename wishes -> folder structure -> destination -> what to match.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.config import settings
from app.doctypes import DOC_TYPES
from app.intent.models import (
    AcademicYearConfig,
    OrganizationRule,
    RuleCondition,
    RuleDestination,
)
from app.topics import SUBJECT_ALIASES

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """\
You are SortSense's natural-language instruction parser.
Your task is to convert the user's file organization request into a structured rule.

Analyze the instruction and output a JSON object matching the schema.

Rules:
1. Extract document_types (e.g. ['exam_paper', 'question_paper'], ['invoice'], ['notes'], ['research_paper'], ['assignment']).
2. Extract subjects or topics (e.g. ['Python'], ['NLP'], ['Physics']).
3. Extract academic_year or year if specified (e.g. '2026', '2025-2026').
4. Extract semester if specified (e.g. 'Semester 4', 'Spring').
5. Extract destination_root (the main target folder mentioned, e.g. 'Examination Papers', 'Programming', 'Research').
6. Extract group_by hierarchy (e.g. ['subject'], ['company', 'year'], ['subject', 'semester']).
7. If the instruction is too vague, ambiguous, or incomplete (e.g. 'organize my files' without any type or target), set is_ambiguous=true and provide a helpful clarification_question.
"""


class ParsedInstructionSchema(BaseModel):
    """Structured reading of an instruction (also the schema given to Gemma when AI is enabled)."""
    model_config = ConfigDict(frozen=True)

    rule_name: str = Field(
        description="A clear, short name for the rule (e.g. 'Current Year Exam Papers', 'Python Assignments')."
    )
    document_types: list[str] = Field(
        default_factory=list,
        description="List of document types mentioned or implied (e.g. ['question_paper', 'exam_paper'])."
    )
    keywords: list[str] = Field(
        default_factory=list,
        description="Key terms or topics to match."
    )
    subjects: list[str] = Field(
        default_factory=list,
        description="Academic or technical subjects (e.g. ['Python', 'NLP'])."
    )
    academic_year: str | None = Field(
        default=None,
        description="Academic year or year mentioned (e.g. '2026')."
    )
    semester: str | None = Field(
        default=None,
        description="Semester mentioned (e.g. 'Semester 2', 'Fall')."
    )
    extensions: list[str] = Field(
        default_factory=list,
        description="Specific file extensions mentioned (e.g. ['pdf', 'py'])."
    )
    destination_root: str | None = Field(
        default=None,
        description="Root target directory name (e.g. 'Examination Papers', 'Research')."
    )
    group_by: list[str] = Field(
        default_factory=list,
        description="Subfolder grouping fields (e.g. ['subject'], ['subject', 'semester'])."
    )
    rename: bool = Field(
        default=False,
        description="Whether the instruction requests renaming files."
    )
    rename_pattern: str | None = Field(
        default=None,
        description="Filename template using {subject}, {type}, {year}, {date}, {company}, {title} or {original}."
    )
    keep_original_name: bool = Field(
        default=False,
        description="True if the instruction says files must not be renamed."
    )
    is_ambiguous: bool = Field(
        default=False,
        description="True if the instruction is ambiguous, vague, or missing critical info."
    )
    clarification_question: str | None = Field(
        default=None,
        description="Question to ask user if is_ambiguous is True."
    )


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

# Words users write for each level of a folder structure -> canonical field.
_FIELDS = {
    "category": "category", "categories": "category",
    "subject": "subject", "subjects": "subject", "topic": "subject", "course": "subject",
    "year": "year", "years": "year", "calendar year": "year",
    "academic year": "academic_year", "academic-year": "academic_year", "academic_year": "academic_year",
    "session": "academic_year",
    "semester": "semester", "sem": "semester", "term": "semester",
    "month": "month", "date": "month",
    "company": "company", "vendor": "company", "sender": "company", "bank": "company", "organization": "company",
    "organisation": "company", "issuer": "company",
    "type": "document_type", "document type": "document_type", "document_type": "document_type", "kind": "document_type",
    "doc type": "document_type",
    "file type": "extension", "extension": "extension", "format": "extension",
}
_FIELD = "(?:" + "|".join(sorted((re.escape(f) for f in _FIELDS), key=len, reverse=True)) + ")"

_EXTENSION_WORDS: dict[str, tuple[str, ...]] = {
    r"pdfs?": ("pdf",), r"text files?|txt(?: files?)?": ("txt",), r"markdown(?: files?)?|md files?": ("md",),
    r"word (?:documents?|files?|docs?)|docx?(?: files?)": ("docx", "doc"),
    r"spreadsheets?|excel(?: (?:files?|sheets?))?": ("xlsx", "xls", "csv", "ods"), r"csvs?": ("csv",),
    r"powerpoints?|pptx?(?: files?)?": ("pptx", "ppt"),
    r"images?|photos?|pictures?|screenshots?": ("jpg", "jpeg", "png", "gif", "webp", "heic", "bmp"),
    r"jpe?gs?": ("jpg", "jpeg"), r"pngs?": ("png",),
    r"videos?": ("mp4", "mkv", "mov", "avi", "webm"), r"audio(?: files?)?|music|songs?|mp3s?": ("mp3", "wav", "m4a", "flac", "ogg"),
    r"zips?(?: files?)?|archives": ("zip", "rar", "7z", "tar", "gz"),
    r"installers?": ("exe", "msi", "dmg", "deb", "appimage"), r"e-?books?|epubs?": ("epub", "mobi"),
}

_BILLS = ["invoice", "electricity_bill", "water_bill", "gas_bill", "phone_bill"]
# Phrases with a wider or narrower meaning than the registry's aliases.
_TYPE_PHRASES: list[tuple[str, list[str]]] = [
    (r"exam(?:ination)?s?(?: question)?(?: papers?)?|question papers?|test papers?|previous year papers?",
     ["examination_paper", "question_paper"]),
    (r"utility bills?", _BILLS[1:]),
    (r"notes", ["lecture_notes"]),
]
# Aliases too vague to mean a document type inside a sentence.
_VAGUE_ALIASES = {"bank", "banking", "results", "papers", "water", "gas", "electricity", "tax", "health", "study",
                  "job", "statements", "applications", "policies", "bookings", "trips", "legal", "medical", "travel",
                  "employment", "research", "minutes", "meetings", "salary", "insurance"}


def _plural_tolerant(phrase: str) -> str:
    """'bank statements' also matches 'bank statement'."""
    words = phrase.split()
    last = words[-1]
    stem = last[:-1] if last.endswith("s") and not last.endswith("ss") else last
    return r"[\s\-]+".join([*(re.escape(w) for w in words[:-1]), re.escape(stem) + "s?"])


def _type_patterns() -> list[tuple[re.Pattern[str], list[str]]]:
    table = [(pat, slugs, len(pat)) for pat, slugs in _TYPE_PHRASES]
    for t in DOC_TYPES:
        for alias in {t.label.lower(), *t.aliases} - _VAGUE_ALIASES:
            table.append((_plural_tolerant(alias), [t.slug], len(alias)))
    table.append((r"bills?", _BILLS, 0))  # last: 'electricity bills' is consumed before plain 'bills'
    table.sort(key=lambda row: row[2], reverse=True)
    return [(re.compile(rf"(?<!\w)(?:{pat})(?!\w)", re.I), slugs) for pat, slugs, _ in table]


_TYPE_PATTERNS = _type_patterns()
_SUBJECT_PATTERNS = sorted(
    ((re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)", re.I), subject, len(alias))
     for subject, names in SUBJECT_ALIASES.items() for alias in {subject.lower(), *names}
     if alias not in ("os", "cn", "ai")),     # ordinary words/abbreviations: matched upper-case only, below
    key=lambda row: row[2], reverse=True)
_UPPER_SUBJECTS = {"OS": "Operating Systems", "CN": "Computer Networks", "AI": "Artificial Intelligence"}

_VERBS = (r"put|move|send|save|store|keep|place|file|sort|organi[sz]e|route|group|arrange|structure|go|goes|collect|"
          r"rename|create|make|add|have|see|be|do|get|use|clean|separate|classify|categori[sz]e|transfer|dump|drop|copy")

# Words left over after parsing that carry no matching criteria.
_FILLER = re.compile(
    rf"\b(?:{_VERBS}|moved|saved|stored|kept|sorted|organi[sz]ed|placed|filed|please|always|automatically|every|each|all|"
    r"any|everything|anything|my|the|a|an|this|these|those|that|them|it|its|they|there|here|i|we|you|want|would|like|"
    r"should|must|shall|will|can|could|need|files?|documents?|docs?|downloads?|downloaded|incoming|new|future|matching|"
    r"which|who|are|is|was|be|to|in|into|of|on|for|from|with|as|and|or|then|also|just|only|so|if|when|whenever|"
    r"called|named|folders?|directory|subfolders?|separate|own|type|types|kind|inside|under|by|at|using|"
    r"related|regarding|about|containing|contains?|mentioning|mentions?|word|words|"
    r"programming|other|remaining|rest|stuff|things?|same|way|academic|year|years|current|if)\b", re.I)

_NOT_A_FOLDER = {"", "this", "that", "it", "there", "here", "place", "order", "separate", "a separate", "them", "own",
                 "its own", "their own", "one place", "subfolders", "folders", "subfolder", "folder", "right", "right place",
                 "proper", "correct", "general", "content", "contents", "downloads", "my downloads", "the name", "name"}

_QUOTES = "\"'\u201c\u201d\u2018\u2019`"
_QUOTED = r"[\"\u201c`']([^\"\u201c\u201d`']+)[\"\u201d`']"
# Where an unquoted folder name stops.
_DEST_END = (r"(?=\s*(?:$|[,;!?]|\.(?:\s|$)|\s(?:folder|directory)\b|\s(?:and|then|but)\s+(?:then\s+|also\s+)?"
             rf"(?:{_VERBS}|don'?t|do|never|automatically|all)\b"
             r"|\s(?:by|based|grouped|organi[sz]ed|sorted|structured|using|if|when|whenever|that|which|where|without|"
             r"with|for|instead|please|automatically|every|always|like|as)\b))")

_EXPLAIN = ("I could not work out this instruction. Please say which files (for example 'invoices', 'PDF files' or "
            "'files about blockchain') and which folder (for example 'into Finance/Invoices'). "
            "Could you clarify?")


class InstructionParser:
    """
    Parses natural language instructions into structured OrganizationRule objects.
    """

    def __init__(self, academic_config: AcademicYearConfig | None = None) -> None:
        self.academic_config = academic_config or AcademicYearConfig()

    def parse(
        self,
        instruction: str,
        ollama_client: object | None = None,
        use_ollama: bool | None = None,
        default_destination: str | None = None,
    ) -> tuple[OrganizationRule | None, str | None]:
        """
        Parse instruction into (OrganizationRule, clarification_question).
        If ambiguous or incomplete, returns (None, clarification_question).

        default_destination is used when the sentence itself names no folder.
        An explicit client, or use_ollama=True, asks Gemma first. By default Gemma
        is only a fallback for unclear sentences, and only when the user enabled AI.
        """
        raw = instruction.strip()
        if not raw:
            return None, "Please provide an instruction describing how you want to organize your files."

        parsed: ParsedInstructionSchema | None = None
        if ollama_client is not None or use_ollama:
            parsed = self._try_ollama(raw, ollama_client)
        if parsed is None:
            parsed = self._heuristic_parse(raw, default_destination)
            if parsed.is_ambiguous and use_ollama is None and settings.enable_ai:
                from app.analyzer import OllamaServiceManager
                if OllamaServiceManager.is_available():
                    parsed = self._try_ollama(raw, None) or parsed

        if parsed.is_ambiguous:
            return None, parsed.clarification_question or _EXPLAIN
        if parsed.destination_root and (problem := _destination_problem(parsed.destination_root)):
            return None, problem

        rule = OrganizationRule(
            rule_name=parsed.rule_name,
            raw_instruction=raw,
            conditions=RuleCondition(
                document_types=parsed.document_types,
                keywords=parsed.keywords,
                subjects=parsed.subjects,
                academic_year=parsed.academic_year,
                semester=parsed.semester,
                extensions=parsed.extensions,
            ),
            destination=RuleDestination(root=parsed.destination_root, group_by=parsed.group_by),
            rename=parsed.rename,
            rename_pattern=parsed.rename_pattern,
            keep_original_name=parsed.keep_original_name,
            enabled=True,
        )
        return rule, None

    def _try_ollama(self, instruction: str, client: object | None) -> ParsedInstructionSchema | None:
        try:
            return self._call_ollama(instruction, client)
        except Exception as exc:
            logger.debug("Gemma instruction parsing failed, using the offline parser: %s", exc)
            return None

    def _call_ollama(self, instruction: str, client: object | None) -> ParsedInstructionSchema | None:
        """Call local Gemma via Ollama structured output."""
        if client is None:
            from app.analyzer import _make_client
            client = _make_client()

        response = client.chat(
            model=settings.gemma_model,
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": f"Instruction: {instruction}"},
            ],
            stream=False,
            format=ParsedInstructionSchema.model_json_schema(),
            options={"temperature": 0},
        )
        content = response.message.content or ""
        return ParsedInstructionSchema.model_validate_json(content) if content.strip() else None

    # -- offline parser -------------------------------------------------------

    def _heuristic_parse(self, instruction: str, default_destination: str | None = None) -> ParsedInstructionSchema:
        text = re.sub(r"\s+", " ", instruction.strip())
        text, rename, pattern, keep = _take_rename(text)
        text, group_by, structure_root = _take_structure(text)
        text, destination = _take_destination(text)
        destination = destination or structure_root

        extensions, text = _take_extensions(text)
        phrases, text = _take_phrases(text)
        year, semester, text = self._take_period(text)
        doc_types, text = _take_types(text)
        subjects, text = _take_subjects(text)
        leftovers = _leftover_terms(text)

        keywords = phrases
        # "invoices and prescriptions": unknown nouns next to known types are alternative types.
        # On their own ("put blockchain papers in Crypto") they are topics to look for.
        if doc_types and leftovers and not phrases:
            doc_types += [t for t in leftovers if re.search(r"\b(?:and|or)\b|,|&", instruction, re.I)]
        elif not (doc_types or subjects or extensions or phrases):
            keywords = leftovers

        criteria = bool(doc_types or subjects or extensions or keywords or year or semester)
        everything = bool(re.search(r"\b(?:all|every|everything|any|these|incoming|new)\b", instruction, re.I))

        if not criteria and not ((destination and everything) or group_by):
            return ParsedInstructionSchema(rule_name="Unspecified Rule", is_ambiguous=True, clarification_question=_EXPLAIN)
        only_naming = rename or keep
        if criteria and not destination and not group_by and not only_naming and not doc_types and not subjects:
            # Leftover words alone, with nowhere to go: not enough to act on
            return ParsedInstructionSchema(rule_name="Unspecified Rule", is_ambiguous=True, clarification_question=_EXPLAIN)

        label = self._label(doc_types, subjects, keywords, extensions)
        if not destination and default_destination:
            destination = default_destination
        moves = bool(re.search(r"\b(?:put|move|send|save|store|keep|sort|organi[sz]e|file|group|route)\b", text, re.I))
        if not destination and doc_types and (moves or not only_naming):
            destination = label

        return ParsedInstructionSchema(
            rule_name=destination or label or "Default folder structure",
            document_types=doc_types,
            keywords=keywords,
            subjects=subjects,
            academic_year=year,
            semester=semester,
            extensions=extensions,
            destination_root=destination,
            group_by=group_by,
            rename=rename,
            rename_pattern=pattern,
            keep_original_name=keep,
        )

    @staticmethod
    def _label(doc_types: list[str], subjects: list[str], keywords: list[str], extensions: list[str]) -> str:
        first = (doc_types or subjects or keywords or [e.upper() for e in extensions[:1]] or [""])[0]
        return first.replace("_", " ").title() if doc_types or keywords else first

    def _take_period(self, text: str) -> tuple[str | None, str | None, str]:
        year = semester = None
        if m := re.search(r"\b(20\d\d)\s*[-/]\s*(?:20)?(\d\d)\b", text):
            year, text = f"{m.group(1)}-20{m.group(2)}", text.replace(m.group(0), " ")
        elif m := re.search(r"\b20\d\d\b", text):
            year, text = m.group(0), text.replace(m.group(0), " ")
        elif re.search(r"\b(?:this|current) academic year\b", text, re.I):
            year = self.academic_config.calculate_academic_year(datetime.now(timezone.utc).date())
        elif re.search(r"\bthis year\b", text, re.I):
            year = str(datetime.now(timezone.utc).year)
        if m := re.search(r"\b(semester\s*\d+|sem\s*\d+|(?:spring|fall)(?=\s*(?:semester|term|20\d\d|$)))\b", text, re.I):
            semester, text = m.group(1).title(), text.replace(m.group(0), " ")
        return year, semester, text


# ---------------------------------------------------------------------------
# Steps: each returns what it found and the text without it
# ---------------------------------------------------------------------------

_PLACEHOLDER = re.compile(r"[<{\[]\s*([A-Za-z _-]+?)\s*[>}\]]")


def _take_rename(text: str) -> tuple[str, bool, str | None, bool]:
    """(text, rename?, pattern, keep original name?)"""
    never = re.compile(r",?\s*(?:\b(?:and|but)\s+)?\b(?:(?:do not|don['\u2019]?t|never|without|no need to|not)\s+(?:ever\s+)?renam\w*"
                       r"(?:\s+(?:them|it|these|the files?|files?|my))?"
                       r"|(?:keep|preserve|leave)\s+(?:the\s+|their\s+|its\s+)?(?:original|same|existing)?\s*(?:file\s?)?names?"
                       r"(?:\s+(?:as is|unchanged|intact))?)", re.I)
    if never.search(text):
        return never.sub(" ", text), False, None, True
    m = re.search(rf"\b(?:and\s+)?rename\b(?:\s+(?:them|it|these|the files?|files?))?\s*(?:to|as|like|using|with)\s+"
                  rf"(?:{_QUOTED}|(\S*[<{{]\S+(?:\s\S*[>}}]\S*)*))", text, re.I)
    if m:
        template = (m.group(1) or m.group(2)).rstrip(".,")
        if _PLACEHOLDER.search(template):
            pattern = _PLACEHOLDER.sub(lambda f: "{" + _FIELDS.get(f.group(1).strip().lower(), f.group(1).strip().lower()) + "}", template)
            return text[:m.start()] + " " + text[m.end():], True, pattern, False
    if re.search(r"\brenam\w*", text, re.I):
        return re.sub(r"\s*(?:\band\s+)?\brenam\w*(?:\s+(?:them|it))?(?:\s+(?:properly|automatically|meaningfully|based on (?:their )?contents?))?",
                      " ", text, flags=re.I), True, None, False
    return text, False, None, False


def _field(name: str) -> str | None:
    return _FIELDS.get(re.sub(r"[\s_]+", " ", name.strip(" <>{}[]").lower()))


def _take_structure(text: str) -> tuple[str, list[str], str | None]:
    """
    Folder structure as (text, group_by, root). Understands `<Category>/<Subject>/<Year>`,
    `Finance/{year}`, `Subject/Year`, 'by subject and semester', 'year-wise', 'one folder per month'.
    """
    # 1. A path written with placeholders, or made only of field names
    ph = r"[<{\[][A-Za-z _-]+[>}\]]"
    path = re.search(rf"[{_QUOTES}]?((?:[^\s/\\,{_QUOTES}]+(?: [^\s/\\,{_QUOTES}<{{\[]+)*\s*[/\\>]\s*)*{ph}(?:\s*[/\\>]+\s*(?:{ph}|[\w&-]+))*)[{_QUOTES}]?", text)
    bare = re.search(rf"(?<![\w/\\]){_FIELD}(?:\s*(?:[/\\>]|->|\u2192)\s*{_FIELD})+(?![\w/\\])", text, re.I)
    if path or bare:
        m = path or bare
        body = (path.group(1) if path else bare.group(0))
        parts = [p.strip() for p in re.split(r"\s*(?:->|\u2192|(?<!\w)>(?=\s)|(?<=[>}\]\w])\s*[/\\]\s*|/|\\)\s*", body) if p.strip(" >")]
        root_parts, group_by = [], []
        for part in parts:
            is_field = _field(part) if (path is None or _PLACEHOLDER.fullmatch(part)) else None
            if is_field:
                group_by.append(is_field)
            elif group_by:
                group_by.append("=" + part.strip("<>{}[]"))
            else:
                # the regex may have swallowed leading words: "into Finance" -> "Finance"
                root_parts.append(re.sub(rf"^.*\b(?:into|to|in|like|as|under)\s+", "", part, flags=re.I))
        if group_by:
            absolute = "/" if body.startswith("/") else ""
            return text[:m.start()] + " " + text[m.end():], group_by, (absolute + "/".join(root_parts)) or None

    # 2. Words: "by subject, year and month", "year-wise", "per company"
    listing = re.search(rf"\b(?:by|per|based on|according to|for each|for every)\s+(?:the\s+|their\s+)?({_FIELD}(?:\s*(?:,|and|then|&|/|by)\s*(?:then\s+|by\s+)?{_FIELD})*)\b", text, re.I)
    if listing:
        fields = [_field(f) for f in re.findall(rf"\b{_FIELD}\b", listing.group(1), re.I)]
        return text[:listing.start()] + " " + text[listing.end():], list(dict.fromkeys(f for f in fields if f)), None
    wise = re.findall(rf"\b({_FIELD})[\s-]?wise\b", text, re.I)
    if wise:
        return re.sub(rf"\b{_FIELD}[\s-]?wise\b", " ", text, flags=re.I), [_field(w) for w in wise], None
    return text, [], None


def _clean_destination(raw: str) -> str | None:
    dest = raw.strip().strip(_QUOTES).strip().rstrip(".,;")
    previous = None
    while previous != dest:
        previous = dest
        dest = re.sub(r"^(?:my|the|a|an|this|that|new|existing|separate|folder|directory)\s+", "", dest, flags=re.I)
        dest = re.sub(r"^(?:called|named|titled)\s+", "", dest, flags=re.I).strip().strip(_QUOTES).strip()
    dest = re.sub(r"\s+(?:folder|directory)$", "", dest, flags=re.I)
    return None if dest.lower() in _NOT_A_FOLDER else dest


def _take_destination(text: str) -> tuple[str, str | None]:
    # "create a new folder called X (and put ... there)"
    noun = r"(?:sub)?(?:folder|directory)"
    created = re.search(rf"\b(?:create|make|add|start)\s+(?:me\s+)?(?:a\s+|an\s+|the\s+|another\s+)?(?:new\s+|separate\s+)?{noun}\s+"
                        rf"(?:(?:called|named|titled|for)\s+)?(?:{_QUOTED}|(.+?){_DEST_END})", text, re.I) \
        or re.search(rf"\b(?:create|make)\s+(?:a\s+|an\s+|the\s+)?(?:new\s+)?(?:{_QUOTED}|((?:[\w&-]+\s){{1,4}}?))\s*{noun}\b", text, re.I)
    if created:
        dest = _clean_destination(created.group(1) or created.group(2) or "")
        if dest:
            return text[:created.start()] + " " + text[created.end():], dest

    found: list[tuple[int, int, int, str]] = []  # (strength, start, end, folder)
    prepositions = re.finditer(rf"\b(?P<prep>into|inside|under|within|to|in|at)\s+(?!(?:{_VERBS})\b(?!\s+(?:folder|directory)))"
                               rf"(?:(?:the|my|a|an)\s+)?(?:(?:new\s+)?(?:folder|directory)\s+(?:called\s+|named\s+)?)?(?=(?:{_QUOTED}|(.+?){_DEST_END}))",
                               text, re.I)
    for m in prepositions:
        quoted = m.group(2) is not None
        folder = m.group(2) if quoted else m.group(3)
        dest = _clean_destination(folder or "")
        end = m.end() + (len(folder) + 2 if quoted else len(folder or ""))
        if re.match(r"\s+(?:folder|directory)\b", text[end:], re.I):
            end += re.match(r"\s+(?:folder|directory)\b", text[end:], re.I).end()
        if not dest:
            continue
        strength = 2 if quoted or m.group("prep").lower() in ("into", "inside", "under", "within") else 1
        found.append((strength, m.start(), end, dest))
    if not found:
        return text, None
    # The strongest preposition wins; between equals the last one does ("move files in X to Y")
    _, start, end, dest = max(found, key=lambda f: (f[0], f[1]))
    return text[:start] + " " + text[end:], dest


def _take_extensions(text: str) -> tuple[list[str], str]:
    found: list[str] = []

    def dotted(m: re.Match[str]) -> str:
        found.append(m.group(1).lower())
        return " "

    text = re.sub(r"(?<!\w)\*?\.([A-Za-z][A-Za-z0-9]{1,4})\b", dotted, text)
    for pattern, exts in _EXTENSION_WORDS.items():
        rx = re.compile(rf"(?<!\w)(?:{pattern})(?!\w)", re.I)
        if rx.search(text):
            found.extend(exts)
            text = rx.sub(" ", text)
    return list(dict.fromkeys(found)), text


def _take_phrases(text: str) -> tuple[list[str], str]:
    """Explicit wording: 'containing "project alpha"', 'about blockchain', 'from HDFC Bank'."""
    marker = (r"(?:(?:that\s+|which\s+)?(?:contain(?:ing|s)?|mention(?:ing|s)?|includ(?:ing|es?))(?:\s+the)?(?:\s+(?:words?|phrase|text|keywords?|term))?"
              r"|with(?:\s+the)?\s+(?:words?|phrase|text|keywords?|name)|(?:are\s+|is\s+)?(?:about|related to|regarding|concerning|on the topic of)"
              r"|(?:named|titled|called)|from(?!\s+(?:the\s+)?(?:(?:academic\s+)?(?:year|session)\s+)?20\d\d|\s+(?:my\s+|the\s+)?downloads?\b|\s+(?:this|the|current)\b))")
    terms: list[str] = []
    m = re.search(rf"\b{marker}\s+((?:{_QUOTED}|[^,.;]+?)(?:\s*(?:,|or|and)\s*(?:{_QUOTED}))*)(?=\s*(?:$|[.;]|,?\s(?:should|must|go|goes|in|into|to|get|will)\b))", text, re.I)
    if m:
        body = m.group(1)
        quoted = re.findall(_QUOTED, body)
        candidates = quoted or re.split(r"\s*(?:,|\bor\b|\band\b)\s*", body)
        # A phrase that is itself a known subject or type is better handled by those steps
        if not quoted and (_take_subjects(body)[0] or _take_types(body)[0]):
            return [], text
        for c in candidates:
            c = re.sub(r"^(?:the|my|a|an)\s+", "", c.strip().strip(_QUOTES), flags=re.I)
            if len(c) >= 2:
                terms += ["whatsapp", "-wa0"] if c.lower() == "whatsapp" else [c]
        text = text[:m.start()] + " " + text[m.end():]
    return terms, text


def _take_types(text: str) -> tuple[list[str], str]:
    hits: list[tuple[int, list[str]]] = []
    for rx, slugs in _TYPE_PATTERNS:
        while m := rx.search(text):
            hits.append((m.start(), slugs))
            # same-length blank keeps positions comparable
            text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]
    ordered = [slug for _, slugs in sorted(hits, key=lambda h: h[0]) for slug in slugs]
    return list(dict.fromkeys(ordered)), text


def _take_subjects(text: str) -> tuple[list[str], str]:
    found: list[str] = []
    for rx, subject, _ in _SUBJECT_PATTERNS:
        if rx.search(text):
            found.append(subject)
            text = rx.sub(" ", text)
    for abbreviation, subject in _UPPER_SUBJECTS.items():
        if re.search(rf"\b{abbreviation}\b", text):
            found.append(subject)
            text = re.sub(rf"\b{abbreviation}\b", " ", text)
    return list(dict.fromkeys(found)), text


def _leftover_terms(text: str) -> list[str]:
    """Unknown nouns the user listed, singular so plural and singular both match."""
    terms = []
    for item in re.split(r",|;|\.(?:\s|$)|\band\b|\bor\b|&", text, flags=re.I):
        item = _FILLER.sub(" ", item)
        item = re.sub(r"[^\w\s+#-]", " ", item)
        item = " ".join(w for w in item.split() if len(w) > 1)
        item = re.sub(r"\s+(?:papers?|articles?|material|emails?|pdfs?|notes?)$", "", item, flags=re.I)
        if len(item) < 3 or len(item.split()) > 4:
            continue
        if item.endswith("s") and not item.endswith(("ss", "us", "is")) and len(item) > 4:
            item = item[:-1]
        terms.append(item.lower())
    return list(dict.fromkeys(terms))


def _destination_problem(dest: str) -> str | None:
    """Reject folders that could escape or mean something else on this machine."""
    if ".." in re.split(r"[/\\]", dest):
        return "The folder path cannot contain '..'. Please give the folder's name or its full path."
    if re.match(r"^[A-Za-z]:[/\\]", dest) and not Path(dest).is_absolute():
        return f"'{dest}' is a Windows path, but this computer is not running Windows. Which folder did you mean?"
    if "\0" in dest:
        return "The folder name contains invalid characters."
    return None
