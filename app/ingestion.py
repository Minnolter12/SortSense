"""
SortSense document ingestion.

Converts a file on disk into a NormalizedDocument.
Supports PDF, Word, PowerPoint, Excel, plain text and Markdown, and reads scanned
PDFs and photos of documents with offline text recognition.

All errors are represented in the returned NormalizedDocument rather than
propagated as exceptions, except for programming errors (wrong argument types).
No dependency on the watcher, AI, Ollama, or database layers.
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

from app.document import NormalizedDocument
from app.ocr import IMAGE_EXTENSIONS, MAX_IMAGE_SIDE, MAX_PAGES, PAGE_DPI, load_image, ocr_available, read_images
from app.office import OFFICE_EXTENSIONS, OfficeError, read_office

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Content-type mapping
# ---------------------------------------------------------------------------

_CONTENT_TYPES: dict[str, str] = {
    "pdf": "application/pdf",
    "txt": "text/plain",
    "md":  "text/markdown",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "bmp": "image/bmp", "tif": "image/tiff", "tiff": "image/tiff",
}

_TEXT_EXTENSIONS = {"txt", "md"}
# Files whose content is read. Photos are separate: most of them are not documents.
DOCUMENT_EXTENSIONS = frozenset({"pdf"} | _TEXT_EXTENSIONS | OFFICE_EXTENSIONS)

# PDFium must not be used by two threads at once, and files are processed in parallel.
_pdfium_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _base_fields(path: Path) -> dict:
    """Return the fields that are always the same regardless of outcome."""
    ext = path.suffix.lstrip(".").lower()
    return {
        "file_path":    str(path),
        "file_name":    path.name,
        "extension":    ext,
        "content_type": _CONTENT_TYPES.get(ext, "application/octet-stream"),
    }


def _clean_metadata_title(raw: object) -> str | None:
    """PDF 'Title', minus the 'Microsoft Word - ' prefix and trailing extension authoring tools add."""
    title = re.sub(r"^Microsoft (?:Word|PowerPoint|Excel) - ", "", str(raw or "").strip())
    title = re.sub(r"\.(?:docx?|pdf|pptx?|xlsx?|txt|indd|tex)$", "", title, flags=re.I).strip()
    return title or None


def _make_doc(path: Path, text: str, page_count: int | None, status: str,
              title: str | None = None) -> NormalizedDocument:
    return NormalizedDocument(
        **_base_fields(path),
        text=text,
        character_count=len(text),
        page_count=page_count,
        extraction_status=status,
        title=title,
    )


def _extract_pdf_pdfium(path: Path) -> tuple[str, int, bool, str | None]:
    """Return (text, page_count, encrypted, metadata_title). Raises on unreadable files."""
    import pypdfium2

    scans = []
    with _pdfium_lock:
        try:
            pdf = pypdfium2.PdfDocument(path)
        except pypdfium2.PdfiumError as exc:
            if "password" in str(exc).lower():
                return "", 0, True, None
            raise
        try:
            texts = []
            for number in range(len(pdf)):
                page = pdf[number]
                textpage = page.get_textpage()
                texts.append(textpage.get_text_range().replace("\r\n", "\n").replace("\x00", ""))
                textpage.close()
                page.close()
            text, count = "\n".join(texts), len(texts)
            title = _clean_metadata_title(pdf.get_metadata_dict().get("Title"))
            if not text.strip() and ocr_available():
                scans = [_render(pdf, n) for n in range(min(MAX_PAGES, count))]
        finally:
            pdf.close()
    if scans:  # slow, so other files may use PDFium meanwhile
        text = read_images(scans)
    return text, count, False, title


def _render(pdf, number: int):
    page = pdf[number]
    try:
        # A poster-sized page must not become a gigantic picture
        scale = min(PAGE_DPI / 72, MAX_IMAGE_SIDE / max(*page.get_size(), 1))
        return page.render(scale=scale, grayscale=True).to_pil().copy()
    finally:
        page.close()


def _extract_pdf_pypdf(path: Path) -> tuple[str, int, bool, str | None]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                return "", 0, True, None
        except Exception:
            return "", 0, True, None
    pages = [(page.extract_text() or "") for page in reader.pages]
    try:
        title = _clean_metadata_title(reader.metadata.title if reader.metadata else None)
    except Exception:  # malformed metadata must not lose the text
        title = None
    return "\n".join(pages), len(reader.pages), False, title


def _ingest_pdf(path: Path) -> NormalizedDocument:
    """Extract text from every page of a PDF (PDFium preferred, pypdf fallback)."""
    extractors = []
    try:
        import pypdfium2  # noqa: F401
        extractors.append(_extract_pdf_pdfium)
    except ImportError:
        pass
    try:
        import pypdf  # noqa: F401
        extractors.append(_extract_pdf_pypdf)
    except ImportError:
        pass
    if not extractors:
        raise ImportError("A PDF library is required for PDF ingestion: pip install pypdfium2 (or pypdf)")

    for extract in extractors:
        try:
            text, page_count, encrypted, title = extract(path)
        except Exception as exc:
            logger.warning("PDF extraction with %s failed for %s: %s", extract.__name__, path, exc)
            continue
        if encrypted:
            logger.warning("Encrypted PDF cannot be read: %s", path)
            return _make_doc(path, text="", page_count=None, status="error")
        status = "ok" if text.strip() else "empty"  # e.g. a scan without recognizable text
        return _make_doc(path, text=text, page_count=page_count, status=status, title=title)
    return _make_doc(path, text="", page_count=None, status="error")


def _decode_bytes(raw: bytes) -> str | None:
    """Decode text bytes: BOM-aware UTF-8/UTF-16, then cp1252, then latin-1."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _ingest_text(path: Path) -> NormalizedDocument:
    """Read a plain-text or Markdown file with reasonable encoding handling."""
    try:
        raw = path.read_bytes()
    except Exception as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return _make_doc(path, text="", page_count=None, status="error")
    text = _decode_bytes(raw)
    if text is None or "\x00" in text[:2000]:
        logger.warning("Could not decode %s as text", path)
        return _make_doc(path, text="", page_count=None, status="error")
    status = "ok" if text.strip() else "empty"
    return _make_doc(path, text=text, page_count=None, status=status)


def _ingest_office(path: Path) -> NormalizedDocument:
    try:
        text, count, title = read_office(path)
    except (OfficeError, OSError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return _make_doc(path, text="", page_count=None, status="error")
    return _make_doc(path, text=text, page_count=count, status="ok" if text.strip() else "empty",
                     title=_clean_metadata_title(title))


def _ingest_image(path: Path) -> NormalizedDocument:
    """A photo or scan of a document. An ordinary picture has no text and stays 'unsupported'."""
    image = load_image(path) if ocr_available() else None
    text = read_images([image]) if image is not None else ""
    return _make_doc(path, text=text, page_count=None, status="ok" if text else "unsupported")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def ingest_file(path: str | Path) -> NormalizedDocument:
    """
    Ingest *path* and return a NormalizedDocument.

    Never raises for recoverable errors (missing file, bad PDF, unsupported
    format); those are captured in extraction_status instead.
    """
    path = Path(path).resolve()

    if not path.exists():
        logger.warning("File not found: %s", path)
        return NormalizedDocument(
            **_base_fields(path),
            text="",
            character_count=0,
            page_count=None,
            extraction_status="missing",
        )

    ext = path.suffix.lstrip(".").lower()

    if ext == "pdf":
        return _ingest_pdf(path)

    if ext in _TEXT_EXTENSIONS:
        return _ingest_text(path)

    if ext in OFFICE_EXTENSIONS:
        return _ingest_office(path)

    if ext in IMAGE_EXTENSIONS:
        return _ingest_image(path)

    logger.info("Unsupported extension '%s' for file: %s", ext, path)
    return _make_doc(path, text="", page_count=None, status="unsupported")
