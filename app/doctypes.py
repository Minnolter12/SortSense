"""
Document-type registry and evidence scoring (offline, no LLM).

One table drives classification, folder matching and instruction parsing, so
"electricity bill" means the same thing everywhere in the app.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class DocType:
    slug: str
    label: str                          # human name, used in filenames
    category: str                       # default destination folder
    strong: tuple[str, ...]             # phrases that all but identify the type
    keywords: tuple[str, ...]           # supporting words
    aliases: tuple[str, ...] = ()       # what people call it (folders, instructions)
    headings: tuple[str, ...] = ()      # decisive only when used as a heading
    study: bool = False                 # academic: subject and academic year matter
    record: bool = False                # named "<sender> <label> <date>" rather than by title


DOC_TYPES: tuple[DocType, ...] = (
    DocType("question_paper", "Question Paper", "Education",
            ("question paper", "examination paper", "midterm exam", "final exam", "end semester exam",
             "midterm examination", "final examination", "quiz paper", "exam paper", "sample paper"),
            ("exam", "examination", "midterm", "quiz", "test paper", "maximum marks", "max marks", "answer all"),
            ("exam papers", "exams", "examination papers", "question papers", "previous year papers", "test papers", "pyq"),
            study=True),
    DocType("assignment", "Assignment", "Education",
            ("programming assignment", "lab assignment", "homework assignment", "assignment 1", "assignment 2",
             "assignment 3", "assignment 4", "assignment 5", "assignment no", "lab report"),
            ("assignment", "homework", "lab task", "exercise", "submitted by", "submission date"),
            ("assignments", "homework", "lab reports"), ("assignment", "homework"), study=True),
    DocType("lecture_notes", "Lecture Notes", "Education",
            ("lecture notes", "class notes", "study notes", "course notes", "module notes", "revision notes"),
            ("lecture", "notes", "slides", "chapter", "module"),
            ("notes", "lecture notes", "class notes", "study notes", "lectures"), study=True),
    DocType("syllabus", "Syllabus", "Education",
            ("course syllabus", "course outline", "curriculum outline"),
            ("syllabus", "curriculum", "course objectives", "course outcomes"),
            ("syllabus", "curriculum", "course outline"), ("syllabus",), study=True),
    DocType("admit_card", "Admit Card", "Education",
            ("admit card", "hall ticket"), ("roll no", "exam centre", "examination", "reporting time"),
            ("admit cards", "hall tickets")),
    DocType("marksheet", "Marksheet", "Education",
            ("mark sheet", "marksheet", "grade card", "academic transcript", "statement of marks", "grade sheet"),
            ("cgpa", "sgpa", "marks obtained", "grade", "roll no", "transcript"),
            ("marksheets", "mark sheets", "grade cards", "transcripts", "results")),
    DocType("research_paper", "Research Paper", "Research",
            ("proceedings of", "conference on", "ieee transactions", "acm transactions", "arxiv", "research paper"),
            ("abstract", "introduction", "conclusion", "references", "methodology", "related work"),
            ("research papers", "research", "papers", "journal articles", "thesis", "dissertation"),
            ("abstract",), study=True),
    DocType("circular", "Circular", "Circulars",
            ("official circular", "university circular", "academic circular", "advisory and circular",
             "office of the registrar", "office of the dean", "notification ref", "circular no", "circular ref",
             "notice for the attention", "academic section", "rescheduling of", "practical examinations",
             "scholarship renewal", "hostel fee payment notice", "course registration guidelines"),
            ("circular", "notification", "notice", "advisory", "announcement"),
            ("circulars", "notices", "notifications", "announcements"), ("circular", "notice")),
    DocType("electricity_bill", "Electricity Bill", "Utilities",
            ("electricity bill", "electric bill", "energy bill", "power bill", "electricity charges"),
            ("units consumed", "kwh", "consumer no", "consumer number", "meter reading", "meter no", "sanctioned load",
             "bill month", "electricity", "amount payable", "due date"),
            ("electricity bills", "electricity", "electric bills", "power bills", "energy bills"), record=True),
    DocType("water_bill", "Water Bill", "Utilities",
            ("water bill", "water charges", "sewerage charges"),
            ("consumer no", "meter reading", "water", "jal board", "kilolitre", "amount payable", "due date"),
            ("water bills", "water"), record=True),
    DocType("gas_bill", "Gas Bill", "Utilities",
            ("gas bill", "piped natural gas", "lpg invoice"),
            ("consumer no", "gas", "scm", "meter reading", "cylinder", "amount payable", "due date"),
            ("gas bills", "gas"), record=True),
    DocType("phone_bill", "Phone Bill", "Utilities",
            ("mobile bill", "phone bill", "postpaid bill", "telephone bill", "broadband bill", "internet bill"),
            ("mobile number", "data usage", "postpaid", "broadband", "plan charges", "amount payable", "due date"),
            ("phone bills", "mobile bills", "internet bills", "broadband bills", "telephone bills"), record=True),
    DocType("invoice", "Invoice", "Finance",
            ("tax invoice", "invoice no", "invoice number", "invoice date", "bill to", "proforma invoice"),
            ("invoice", "billing", "billed to", "amount due", "payment due", "total amount", "subtotal", "gstin",
             "vendor", "total", "qty", "due date"),
            ("invoices",), ("invoice",), record=True),
    DocType("receipt", "Receipt", "Finance",
            ("payment receipt", "fee receipt", "receipt no", "receipt number", "receipt for", "cash receipt",
             "payment received", "purchase receipt"),
            ("receipt", "total amount paid", "amount paid", "paid", "transaction id", "fees", "fee payment", "total"),
            ("receipts", "fee receipts", "payment receipts"), ("receipt",), record=True),
    DocType("bank_statement", "Bank Statement", "Finance",
            ("account statement", "bank statement", "statement of account", "credit card statement", "statement period"),
            ("opening balance", "closing balance", "account number", "account no", "ifsc", "withdrawal", "deposit",
             "debit", "credit", "statement"),
            ("bank statements", "statements", "account statements", "bank", "banking"), record=True),
    DocType("payslip", "Payslip", "Finance",
            ("salary slip", "payslip", "pay slip", "salary statement"),
            ("gross salary", "net pay", "basic pay", "deductions", "employee id", "provident fund", "salary"),
            ("payslips", "pay slips", "salary slips", "salary"), record=True),
    DocType("tax_document", "Tax Document", "Taxes",
            ("income tax return", "form 16", "form w 2", "form 1099", "itr acknowledgement", "tax return"),
            ("assessment year", "financial year", "tds", "pan", "taxable income", "income tax"),
            ("tax documents", "tax returns", "taxes", "tax", "income tax", "itr", "tax papers"), record=True),
    DocType("insurance", "Insurance Policy", "Insurance",
            ("insurance policy", "policy schedule", "certificate of insurance", "policy number"),
            ("sum insured", "premium", "insured", "policy holder", "nominee", "insurance"),
            ("insurance", "insurance policies", "policies"), record=True),
    DocType("resume", "Resume", "Resumes",
            ("curriculum vitae",),
            ("work experience", "experience", "education", "skills", "projects", "certifications", "objective"),
            ("resumes", "resume", "cv", "cvs", "curriculum vitae"), ("resume", "cv"), record=True),
    DocType("offer_letter", "Offer Letter", "Employment",
            ("offer letter", "offer of employment", "appointment letter", "letter of appointment", "experience letter",
             "relieving letter"),
            ("joining date", "compensation", "designation", "employment", "ctc", "probation"),
            ("offer letters", "employment", "appointment letters"), record=True),
    DocType("contract", "Agreement", "Legal",
            ("rental agreement", "rent agreement", "lease agreement", "non disclosure agreement", "service agreement",
             "employment agreement", "this agreement is made", "this agreement is entered", "memorandum of understanding",
             "sale deed", "power of attorney"),
            ("agreement", "contract", "lease", "party", "parties", "landlord", "tenant", "witness", "hereby",
             "terms and conditions"),
            ("contracts", "agreements", "legal", "legal documents", "lease", "ndas")),
    DocType("medical_report", "Medical Report", "Medical",
            ("medical report", "blood test", "pathology report", "discharge summary", "test report", "lab test report",
             "diagnostic report", "medical certificate", "prescription", "radiology report"),
            ("patient", "patient name", "diagnosis", "doctor", "hospital", "specimen", "haemoglobin", "hemoglobin",
             "reference range", "dosage", "clinic", "referred by"),
            ("medical", "medical reports", "health", "health records", "prescriptions", "medical records"), record=True),
    DocType("travel_ticket", "Ticket", "Travel",
            ("boarding pass", "e ticket", "eticket", "flight ticket", "train ticket", "travel itinerary",
             "electronic reservation slip", "booking confirmation", "hotel booking"),
            ("pnr", "passenger", "flight", "departure", "arrival", "seat", "gate", "check in", "itinerary"),
            ("travel", "tickets", "travel tickets", "flight tickets", "boarding passes", "trips", "bookings"), record=True),
    DocType("certificate", "Certificate", "Personal",
            ("certificate of completion", "certificate of appreciation", "certificate of participation",
             "certificate of achievement", "hereby certifies that", "certifies that", "this is to certify"),
            ("certificate", "certify", "certified", "awarded to", "successfully completed"),
            ("certificates", "certifications"), ("certificate",)),
    DocType("meeting_minutes", "Meeting Minutes", "Meetings",
            ("minutes of meeting", "meeting minutes", "minutes of the meeting", "meeting notes"),
            ("agenda", "attendees", "action items", "minutes", "chaired by"),
            ("meetings", "meeting notes", "minutes", "meeting minutes"), ("agenda",)),
    DocType("letter", "Letter", "Letters",
            ("leave application", "application for leave", "letter of recommendation", "cover letter"),
            ("dear sir", "dear madam", "yours sincerely", "yours faithfully", "thanking you", "to whom it may concern"),
            ("letters", "applications")),
)

BY_SLUG = {t.slug: t for t in DOC_TYPES}

# What users call the broad category folders.
CATEGORY_ALIASES: dict[str, tuple[str, ...]] = {
    "Utilities": ("utilities", "utility bills", "bills", "household bills", "bills and utilities"),
    "Finance": ("finance", "finances", "financial", "financial documents", "accounts", "money"),
    "Education": ("education", "academic", "academics", "study", "studies", "study material", "college", "school",
                  "university", "coursework"),
    "Research": ("research",), "Circulars": ("circulars", "notices"), "Personal": ("personal",),
    "Legal": ("legal",), "Travel": ("travel", "trips"), "Medical": ("medical", "health", "healthcare"),
    "Insurance": ("insurance",), "Taxes": ("taxes", "tax"), "Resumes": ("resumes", "career", "job applications"),
    "Employment": ("employment", "job", "career"), "Meetings": ("meetings",), "Letters": ("letters",),
}

_AMOUNT = re.compile(r"(?:\u20b9|\$|\u20ac|\u00a3|\brs\.?|\binr|\busd|\beur|\bgbp)\s?\d", re.I)
_RESUME_SECTIONS = {"experience", "work experience", "professional experience", "education", "skills", "technical skills",
                    "projects", "objective", "summary", "certifications", "achievements", "internships"}


def normalize(text: str) -> str:
    """Lower-case words separated by single spaces; punctuation and underscores removed."""
    return " ".join(re.sub(r"[\W_]+", " ", text.lower()).split())


@lru_cache(maxsize=4096)
def _phrase(phrase: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)")


def contains_phrase(normalized_text: str, phrase: str) -> bool:
    return bool(phrase) and phrase in normalized_text and bool(_phrase(phrase).search(normalized_text))


def _count(haystack: str, phrases: tuple[str, ...]) -> int:
    return sum(1 for p in phrases if contains_phrase(haystack, p))


@dataclass(frozen=True)
class TypeResult:
    doc_type: DocType | None
    score: float = 0.0
    matched: tuple[str, ...] = ()
    rival: DocType | None = None         # a different-category type with nearly equal evidence


def _titled(heading: str, word: str) -> bool:
    """True for 'Invoice', 'Invoice INV 2024 001' or 'Holiday Notice', not 'Topic Abstract Classes'."""
    if heading == word:
        return True
    words = heading.split()
    return word != "abstract" and (len(words) <= 5 and words[0] == word or len(words) <= 3 and words[-1] == word)


def _text_score(t: DocType, body: str, headings: list[str], has_amount: bool, resume_sections: int) -> float:
    strong = _count(body, t.strong)
    keywords = _count(body, t.keywords)
    in_heading = any(_count(h, t.strong) or any(_titled(h, word) for word in t.headings) for h in headings)
    if t.slug == "resume" and resume_sections >= 3:
        strong += 2
    if strong:
        score = 0.50 + 0.15 * (strong - 1)
    elif in_heading:
        score = 0.50
    elif keywords:
        return min(0.50, 0.20 + 0.10 * (keywords - 1))
    else:
        return 0.0
    score += 0.10 * min(keywords, 2) + (0.15 if in_heading else 0.0)
    if t.record and has_amount and t.category in ("Finance", "Utilities"):
        score += 0.05
    return score


def classify_type(text: str, filename: str) -> TypeResult:
    """Best document type for the text plus filename, as an evidence score the caller caps."""
    body = normalize(text[:6000])
    lines = [ln for ln in text[:6000].splitlines() if ln.strip()]
    # A heading is a short line near the top - not a sentence that merely mentions the phrase.
    headings = [n for ln in lines[:6] if (n := normalize(ln)) and len(n.split()) <= 8 and not ln.rstrip().endswith(".")]
    name = normalize(re.sub(r"\.[A-Za-z0-9]{1,5}$", "", filename))
    has_amount = bool(_AMOUNT.search(text[:6000]))
    sections = len({normalize(ln) for ln in lines} & _RESUME_SECTIONS)

    scored: list[tuple[float, DocType]] = []
    for t in DOC_TYPES:
        in_text = _text_score(t, body, headings, has_amount, sections)
        in_name = 0.45 if _count(name, t.strong) else 0.25 if _count(name, t.keywords + t.headings) else 0.0
        if in_text >= 0.50:
            in_name /= 2  # clear content outweighs whatever the sender called the file
        total = in_text + in_name + (0.10 if in_text and in_name else 0.0)
        if total:
            scored.append((round(total, 3), t))
    if not scored:
        return TypeResult(None)
    scored.sort(key=lambda s: s[0], reverse=True)
    top, best = scored[0]
    rival = next((t for s, t in scored[1:] if t.category != best.category and s >= 0.50 and top - s < 0.10), None)
    matched = tuple(p for p in best.strong + best.keywords if contains_phrase(body, p) or contains_phrase(name, p))
    return TypeResult(best, top, matched, rival)
