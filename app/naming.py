"""
SortSense filename policy (offline, pure Python, no filesystem access).

Answers two questions:
  * is this filename already descriptive, or is it junk like ``DOC-WA0012``?
  * given a content-based suggestion, what should the file finally be called?
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_STEM = 80

WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)

# Words that say nothing about *which* document this is. A name made only of these
# (plus numbers, dates and ids) is treated as generic.
_GENERIC_WORDS = frozenset("""
    a an and the of for to in on my your new old final draft copy copie duplicate version ver rev revised updated latest
    doc docs document documents file files img image images pic picture photo scan scans scanned scanner scanning
    screenshot screen shot capture wa whatsapp telegram signal messenger media attachment attach attached
    download downloads downloaded unnamed untitled noname temp tmp sample example misc random other data output
    export exported print printed printout page pages text txt pdf md docx note notes test adobe camscanner microsoft
    word office lens at am pm vid video audio aud ptt pxl dsc dcim received sent forwarded fwd share shared mail email
    invoice bill receipt statement report letter form paper question assignment homework lecture resume cv certificate
    notice circular inv no num number ref id
    jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june july august september
    october november december
""".split())

# Two-letter tokens that do carry meaning on their own.
_SHORT_MEANINGFUL = frozenset({"os", "ml", "ai", "cn", "ds", "hr", "it"})

_APP_NAMES = re.compile(r"whatsapp|telegram|camscanner|screenshot|microsoft word", re.I)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_HEX = re.compile(r"(?<![a-z0-9])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,}(?![a-z0-9])", re.I)


def _informative(token: str) -> bool:
    low = token.lower()
    if low in _GENERIC_WORDS:
        return False
    if not token.isascii():
        return any(ch.isalpha() for ch in token)
    if len(low) == 2:
        return low in _SHORT_MEANINGFUL
    if len(low) < 3:
        return False
    if re.search(r"[aeiouy]", low):
        return True
    return token.isupper() and len(token) <= 5  # acronyms: HDFC, DBMS, SQL


def _looks_random(chunk: str) -> bool:
    """Ids such as ``xKq29fLmZ0p``: letters and digits interleaved in tiny runs."""
    if len(chunk) < 8 or not chunk.isascii() or not chunk.isalnum():
        return False
    runs = re.findall(r"[A-Za-z]+|\d+", chunk)
    letter_runs = [r for r in runs if r.isalpha()]
    return len(runs) >= 4 and bool(letter_runs) and max(map(len, letter_runs)) <= 4


def is_generic_filename(name: str) -> bool:
    """
    True when *name* does not describe its content (WhatsApp ids, hashes, 'Document1',
    'scan 003', bare type words such as 'invoice'). Good names return False.
    """
    stem = Path(name).stem if re.search(r"\.[A-Za-z0-9]{1,5}$", name) else name
    stem = _APP_NAMES.sub(" ", stem)
    stem = _HEX.sub(" ", _UUID.sub(" ", stem))
    for chunk in re.split(r"[^\w]+|_", stem):
        if not chunk or _looks_random(chunk):
            continue
        # split camelCase and letter/digit boundaries: "Document1" -> Document, 1
        for token in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+|[^\W\d_a-zA-Z][^\W\d_]*", chunk):
            if not token.isdigit() and _informative(token):
                return False
    return True


def clean_folder_name(raw: str, fallback: str = "") -> str:
    """Folder name safe on Windows and POSIX, spaces preserved ('Discrete Mathematics')."""
    name = ILLEGAL_CHARS.sub("", unicodedata.normalize("NFC", raw or "").replace("..", "")).strip(" .")
    name = re.sub(r"\s+", " ", name)[:MAX_STEM].strip(" .")
    if name.split(".")[0].upper() in WINDOWS_RESERVED:
        name = f"safe_{name}"
    return name or fallback


def clean_filename(raw: str, original_name: str) -> str:
    """Safe filename that always keeps the original file's extension."""
    ext = Path(original_name).suffix
    base = unicodedata.normalize("NFC", (raw or "").strip())
    if ext and base.lower().endswith(ext.lower()):
        base = base[: -len(ext)]
    for other_ext in (".pdf", ".txt", ".md", ".docx", ".doc"):
        if base.lower().endswith(other_ext):
            base = base[: -len(other_ext)]
    base = ILLEGAL_CHARS.sub("", base.replace("..", ""))
    base = re.sub(r"\s+", "_", base).strip("._ ")[:MAX_STEM].rstrip("._ ")
    if not base or base.split(".")[0].upper() in WINDOWS_RESERVED:
        return original_name
    return f"{base}{ext}"


def choose_filename(original_name: str, suggested: str, *, force: bool = False, keep: bool = False) -> str:
    """
    Apply the rename policy.

    A descriptive original is left exactly as it is; a generic one takes the
    content-based suggestion. ``force``/``keep`` carry an explicit user rule.
    """
    if keep or not (suggested or "").strip():
        return original_name
    if not force and not is_generic_filename(original_name):
        return original_name
    return clean_filename(suggested, original_name)
