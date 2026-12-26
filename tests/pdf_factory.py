"""Small PDFs written by hand, so tests need no PDF-writing library."""
from __future__ import annotations

import io
import zlib
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def make_pdf(path: Path, *pages: str, title: str = "") -> Path:
    """One page per string (blank for ''), one line of real text per line."""
    objects = ["<</Type/Catalog/Pages 2 0 R>>", "", "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
               f"<</Title({title})>>"]
    kids = []
    for text in pages:
        lines = " ".join(f"({ln.replace(chr(92), chr(92) * 2).replace('(', chr(92) + '(').replace(')', chr(92) + ')')}) Tj T*"
                         for ln in text.splitlines())
        stream = f"BT /F1 12 Tf 14 TL 72 720 Td {lines} ET"
        objects.append(f"<</Length {len(stream)}>>stream\n{stream}\nendstream")
        kids.append(len(objects) + 1)
        objects.append(f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents {len(objects)} 0 R"
                       "/Resources<</Font<</F1 3 0 R>>>>>>")
    objects[1] = f"<</Type/Pages/Count {len(kids)}/Kids[{' '.join(f'{k} 0 R' for k in kids)}]>>"
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010} 00000 n \n".encode() for o in offsets)
    out += f"trailer<</Size {len(objects) + 1}/Root 1 0 R/Info 4 0 R>>\nstartxref\n{xref}\n%%EOF".encode()
    path.write_bytes(out)
    return path


def page_image(text: str) -> Image.Image:
    """An A4 page at 150 dpi, as a scanner would produce it."""
    image = Image.new("L", (1240, 1754), 255)
    ImageDraw.Draw(image).multiline_text((150, 150), text, fill=0, font=ImageFont.load_default(28), spacing=12)
    return image


def scanned_pdf(path: Path, text: str) -> Path:
    page_image(text).save(path, "PDF", resolution=150)
    return path
