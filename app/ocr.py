"""
Offline text recognition for scanned PDFs and photos of documents.

The tesserocr package contains the Tesseract engine; only a language file is needed, and the
English one ships in assets/tessdata. Without tesserocr, scans simply go to review unread. To add a language, put its .traineddata file in ~/.sortsense/tessdata.
"""
from __future__ import annotations

import logging
import re
import sys
import threading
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
# Recognition keeps a processor core busy; the computer should stay usable meanwhile
_slots = threading.BoundedSemaphore(2)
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


def ocr_available() -> bool:
    if _languages() is None:
        return False
    try:
        import tesserocr  # noqa: F401
    except ImportError:
        return False
    return True


def _plain_path(folder: str) -> str:
    """Tesseract cannot open paths with, say, Hindi letters on Windows; the 8.3 short path can stand in."""
    if sys.platform != "win32" or folder.isascii():
        return folder
    import ctypes

    buffer = ctypes.create_unicode_buffer(1024)
    length = ctypes.windll.kernel32.GetShortPathNameW(folder, buffer, len(buffer))
    return buffer.value if 0 < length < len(buffer) else folder


def read_images(images: list) -> str:
    """Text of the pages (Pillow images), or '' when there is none worth using."""
    available = _languages()
    if available is None:
        return ""
    folder, languages = available
    try:
        import tesserocr

        with _slots, tesserocr.PyTessBaseAPI(path=_plain_path(folder), lang=languages) as engine:
            pages = []
            for image in images:
                engine.SetImage(image)
                engine.SetSourceResolution(PAGE_DPI)
                pages.append(engine.GetUTF8Text())
        return _meaningful("\n".join(pages))
    except Exception as exc:
        logger.warning("Text recognition failed: %s", exc)
        return ""


def load_image(path: Path):
    """The picture upright, grey and at a readable size. None when it cannot be a document."""
    from PIL import Image, ImageOps

    try:
        with Image.open(path) as image:
            if min(image.size) < MIN_IMAGE_SIDE or image.width * image.height > MAX_PIXELS:
                return None
            image.draft("L", (MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))  # lets JPEG decode at a smaller size
            image = ImageOps.exif_transpose(image).convert("L")
            image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            return image
    except Exception as exc:  # Pillow raises many types for damaged files
        logger.info("Not a readable image: %s (%s)", path.name, exc)
        return None
