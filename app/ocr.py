"""
Offline text recognition for scanned PDFs and photos of documents.

PyMuPDF contains the Tesseract engine; only a language file is needed, and the English one ships
in assets/tessdata. To add a language, put its .traineddata file in ~/.sortsense/tessdata.
"""
from __future__ import annotations

import io
import logging
import re
from pathlib import Path

from app.config import settings
from app.resources import get_resource_path

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "bmp", "tif", "tiff"})
MAX_PAGES = 3           # the type, date and sender are at the start
PAGE_DPI = 200
MAX_IMAGE_SIDE = 2600   # pixels; about an A4 page at 220 dpi
MIN_IMAGE_SIDE = 300    # icons and thumbnails hold no document
MAX_PIXELS = 120_000_000
_WORD = re.compile(r"[^\W\d_]{3,}")


def _languages() -> tuple[str, str] | None:
    """(folder, 'eng+hin') or None when recognition is unavailable or switched off."""
    if not settings.ocr:
        return None
    for folder in (Path.home() / ".sortsense" / "tessdata", get_resource_path("assets/tessdata")):
        found = sorted(p.stem for p in folder.glob("*.traineddata")) if folder.is_dir() else []
        if found:
            return str(folder), "+".join(found)
    return None


def _meaningful(text: str) -> str:
    """Recognition 'reads' textures and logos as stray letters; those must not become names."""
    words = _WORD.findall(text)
    return text if len(words) >= 5 and sum(map(len, words)) >= 0.4 * len("".join(text.split())) else ""


def _read_page(page, dpi: int, folder: str, languages: str) -> str:
    textpage = page.get_textpage_ocr(dpi=dpi, full=True, language=languages, tessdata=folder)
    return page.get_text(textpage=textpage)


def ocr_pdf(doc) -> str:
    """Text of the first pages of an open PyMuPDF document that has none of its own."""
    available = _languages()
    if available is None:
        return ""
    try:
        return _meaningful("\n".join(_read_page(doc[i], PAGE_DPI, *available) for i in range(min(MAX_PAGES, len(doc)))))
    except Exception as exc:
        logger.warning("Text recognition failed: %s", exc)
        return ""


def load_image(path: Path) -> bytes | None:
    """The picture upright, grey and at a readable size, as PNG. None when it cannot be a document."""
    from PIL import Image, ImageOps

    try:
        with Image.open(path) as image:
            if min(image.size) < MIN_IMAGE_SIDE or image.width * image.height > MAX_PIXELS:
                return None
            image.draft("L", (MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))  # lets JPEG decode at a smaller size
            image = ImageOps.exif_transpose(image).convert("L")
            image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            out = io.BytesIO()
            image.save(out, "PNG", dpi=(72, 72))  # one point per pixel
            return out.getvalue()
    except Exception as exc:  # Pillow raises many types for damaged files
        logger.info("Not a readable image: %s (%s)", path.name, exc)
        return None


def ocr_image(png: bytes) -> str:
    available = _languages()
    if available is None:
        return ""
    import pymupdf

    try:
        with pymupdf.open(stream=png, filetype="png") as doc:
            return _meaningful(_read_page(doc[0], 72, *available))
    except Exception as exc:
        logger.warning("Text recognition failed: %s", exc)
        return ""
