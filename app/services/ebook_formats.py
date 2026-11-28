"""Ebook formats beyond EPUB: PDF and Kindle MOBI/AZW3. One entry point, `parse_ebook`.

PDF: metadata and the first page (rendered as the cover) via pypdfium2, the PDF engine used
by Chrome; an ISBN is searched for in the text of the first pages.

MOBI/AZW3: a PalmDB container. Record 0 holds the MOBI header (title, text encoding, first
image record) followed by EXTH records (100 author, 101 publisher, 103 description,
104 ISBN, 105 subject, 106 date, 201 cover offset, 503 title). Parsed by hand with strict
bounds checks; DRM-protected files still expose this metadata.
"""

import re
import struct
import threading
from io import BytesIO
from typing import Any

from app.services.epub import EpubError, EpubMeta, parse_epub
from app.services.isbn import to_isbn13

# extension → (media type, human label)
FORMATS = {
    "epub": ("application/epub+zip", "EPUB"),
    "pdf": ("application/pdf", "PDF"),
    "mobi": ("application/x-mobipocket-ebook", "MOBI"),
    "azw3": ("application/vnd.amazon.ebook", "AZW3"),
}
ACCEPT = ",".join([f".{ext}" for ext in FORMATS] + [mt for mt, _ in FORMATS.values()])

_ISBN_TEXT = re.compile(
    r"ISBN(?:[-\s]?1[03])?[:\s]*((?:97[89][\s-]?)?(?:\d[\s-]?){9}[\dXx])", re.IGNORECASE
)
_YEAR = re.compile(r"(1[5-9]\d\d|20\d\d)")
MAX_PDF_TEXT_PAGES = 6
COVER_RENDER_PX = 1200  # longest side of the rendered first page
# PDFium is not thread-safe, and uploads parse in worker threads: one document at a time.
_PDFIUM_LOCK = threading.Lock()


def extension_of(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def sniff(data: bytes, ext: str) -> str | None:
    """Confirm the content matches the extension (don't trust names alone)."""
    if ext == "epub" and data[:2] == b"PK":
        return "epub"
    if ext == "pdf" and data[:5] == b"%PDF-":
        return "pdf"
    if ext in ("mobi", "azw3") and data[60:68] == b"BOOKMOBI":
        return ext
    return None


def parse_ebook(data: bytes, ext: str) -> EpubMeta:
    kind = sniff(data, ext)
    if kind is None:
        raise EpubError(f"That file isn't a valid {FORMATS.get(ext, ('', ext.upper()))[1]} file.")
    if kind == "epub":
        return parse_epub(data)
    if kind == "pdf":
        return parse_pdf(data)
    return parse_mobi(data)


# --- PDF -------------------------------------------------------------------------------------


def _find_isbn(text: str) -> str | None:
    for match in _ISBN_TEXT.finditer(text):
        if isbn := to_isbn13(match.group(1)):
            return isbn
    return None


def parse_pdf(data: bytes) -> EpubMeta:
    with _PDFIUM_LOCK:
        return _parse_pdf(data)


def _parse_pdf(data: bytes) -> EpubMeta:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError:
        raise EpubError("That PDF is damaged or password-protected.") from None
    try:
        info = pdf.get_metadata_dict()
        title = " ".join((info.get("Title") or "").split())[:500]
        author = " ".join((info.get("Author") or "").split())
        # Split on ";", "and", "&" only: a comma may sit inside one name ("Cialdini, Robert").
        authors = [a.strip() for a in re.split(r";| and | & ", author) if a.strip()][:10]
        subjects = [s.strip() for s in re.split(r"[;,]", info.get("Keywords") or "") if s.strip()]
        text = ""
        for index in range(min(len(pdf), MAX_PDF_TEXT_PAGES)):
            page = pdf[index]
            text += page.get_textpage().get_text_range() + "\n"
        cover = _render_cover(pdf, pdfium.PdfiumError) if len(pdf) else None
        return EpubMeta(
            title=title,
            authors=authors,
            year=None,  # CreationDate is when the file was made; the ISBN lookup fills the year
            isbn13=_find_isbn(text),
            subjects=subjects[:30],
            description=(info.get("Subject") or "")[:5000],
            cover=cover,
        )
    except pdfium.PdfiumError:
        raise EpubError("That PDF couldn't be read.") from None
    finally:
        pdf.close()


def _render_cover(pdf: Any, pdfium_error: type[Exception]) -> bytes | None:
    """The first page as a JPEG, or None: a page that won't render shouldn't reject a PDF
    whose metadata and text were read fine."""
    try:
        first = pdf[0]
        # Bound the bitmap: a poster-sized page at a fixed scale could need gigabytes.
        longest = max(first.get_width(), first.get_height(), 1.0)
        image = first.render(scale=min(1.5, COVER_RENDER_PX / longest)).to_pil()
        buffer = BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=85)
        return buffer.getvalue()
    except (pdfium_error, OSError, ValueError, SystemError):
        return None


# --- MOBI / AZW3 ------------------------------------------------------------------------------


def _u16(data: bytes, offset: int) -> int:
    return int(struct.unpack_from(">H", data, offset)[0])


def _u32(data: bytes, offset: int) -> int:
    return int(struct.unpack_from(">I", data, offset)[0])


def _records(data: bytes) -> list[tuple[int, int]]:
    """(start, end) byte ranges of the PalmDB records."""
    count = _u16(data, 76)
    if count == 0 or 78 + count * 8 > len(data):
        raise EpubError("That Kindle file is damaged.")
    starts = [_u32(data, 78 + i * 8) for i in range(count)]
    ranges = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < count else len(data)
        if not 0 <= start <= end <= len(data):
            raise EpubError("That Kindle file is damaged.")
        ranges.append((start, end))
    return ranges


def parse_mobi(data: bytes) -> EpubMeta:
    try:
        records = _records(data)
        start, end = records[0]
        rec0 = data[start:end]
        if rec0[16:20] != b"MOBI":
            raise EpubError("That Kindle file has no MOBI header.")
        header_len = _u32(rec0, 20)
        # Offsets below are from the start of record 0 (MOBI header begins at byte 16).
        encoding = "utf-8" if _u32(rec0, 28) == 65001 else "cp1252"
        name_off, name_len = _u32(rec0, 84), _u32(rec0, 88)
        title = rec0[name_off : name_off + name_len].decode(encoding, "replace")
        first_image = _u32(rec0, 108) if header_len >= 0x60 else 0xFFFFFFFF
        exth: dict[int, list[bytes]] = {}
        if header_len >= 0x74 and _u32(rec0, 128) & 0x40:
            pos = 16 + header_len
            if rec0[pos : pos + 4] == b"EXTH":
                count = _u32(rec0, pos + 8)
                pos += 12
                for _ in range(min(count, 1000)):
                    if pos + 8 > len(rec0):  # truncated EXTH: keep what was read
                        break
                    kind, length = _u32(rec0, pos), _u32(rec0, pos + 4)
                    if length < 8 or pos + length > len(rec0):
                        break
                    exth.setdefault(kind, []).append(rec0[pos + 8 : pos + length])
                    pos += length
    except struct.error:
        raise EpubError("That Kindle file is damaged.") from None

    def text(kind: int) -> list[str]:
        return [" ".join(v.decode(encoding, "replace").split()) for v in exth.get(kind, []) if v]

    title = (text(503) or [title])[0].strip()[:500]
    isbn = next((i for i in (to_isbn13(v) for v in text(104)) if i), None)
    year_match = _YEAR.search((text(106) or [""])[0])
    cover = None
    if first_image != 0xFFFFFFFF and exth.get(201) and len(exth[201][0]) >= 4:
        index = first_image + struct.unpack(">I", exth[201][0][:4])[0]
        if 0 <= index < len(records):
            c_start, c_end = records[index]
            cover = data[c_start:c_end] or None
    import html

    description = html.unescape(re.sub(r"<[^>]+>", " ", (text(103) or [""])[0]))
    return EpubMeta(
        title=title,
        authors=text(100)[:10],
        publisher=next(iter(text(101)), None),
        year=int(year_match.group(1)) if year_match else None,
        isbn13=isbn,
        language=next(iter(text(524)), None),
        subjects=text(105)[:30],
        description=" ".join(description.split())[:5000],
        cover=cover,
    )
