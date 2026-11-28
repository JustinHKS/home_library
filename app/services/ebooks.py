"""Ebooks: store uploaded files (EPUB, PDF, MOBI, AZW3) as catalog entries (format="ebook"),
serve and delete them."""

import hashlib
import logging
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.errors import UserError
from app.models import EBOOK, Book, User
from app.services import covers
from app.services.ebook_formats import FORMATS, extension_of, parse_ebook
from app.services.epub import EpubError
from app.services.lookup import lookup_isbn

logger = logging.getLogger(__name__)

# Cloudflare's free plan caps request bodies at 100 MB, so a single upload can't be larger.
MAX_EBOOK_BYTES = 95 * 1024 * 1024


@dataclass
class UploadResult:
    filename: str
    book: Book | None = None
    duplicate_of: Book | None = None
    error: str | None = None
    pending_cover: bytes | None = None  # embedded cover, processed after the response


def ebook_dir(data_dir: Path) -> Path:
    path = data_dir / "ebooks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def ebook_file(data_dir: Path, book_id: int, ext: str = "epub") -> Path:
    return ebook_dir(data_dir) / f"{book_id}.{ext}"


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _title_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    return " ".join(re.sub(r"[_\-]+", " ", stem).split())[:500] or "Untitled ebook"


def store_ebook(
    db: Session,
    data_dir: Path,
    data: bytes,
    filename: str,
    added_by: User | None,
    *,
    defer_cover: bool = False,
) -> UploadResult:
    """Validate and store one ebook. Duplicates (same file contents) are skipped.

    With `defer_cover`, the embedded cover is returned in `pending_cover` for a background
    task instead of being resized now (keeps big uploads responsive on the Pi)."""
    result = UploadResult(filename=filename)
    ext = extension_of(filename)
    if ext not in FORMATS:
        result.error = "Unsupported file type. Use EPUB, PDF, MOBI or AZW3."
        return result
    if len(data) > MAX_EBOOK_BYTES:
        result.error = "File is larger than 95 MB."
        return result
    digest = hashlib.sha256(data).hexdigest()
    if existing := db.scalar(select(Book).where(Book.ebook_sha256 == digest)):
        result.duplicate_of = existing
        return result
    try:
        meta = parse_ebook(data, ext)
    except EpubError as exc:
        result.error = str(exc)
        return result

    book = Book(
        format=EBOOK,
        title=meta.title or _title_from_filename(filename),
        authors=", ".join(meta.authors)[:500],
        publisher=(meta.publisher or "")[:200] or None,
        year=meta.year,
        isbn13=meta.isbn13,
        subjects=", ".join(meta.subjects)[:2000],
        description=meta.description,
        ebook_filename=Path(filename).name[:255],
        ebook_size=len(data),
        ebook_sha256=digest,
        ebook_ext=None if ext == "epub" else ext,
        added_by=added_by,
    )
    db.add(book)
    db.flush()  # assigns book.id for the file name
    try:
        _write_atomic(ebook_file(data_dir, book.id, ext), data)
    except OSError:
        db.rollback()
        raise
    if meta.cover and defer_cover:
        result.pending_cover = meta.cover
    elif meta.cover:
        try:
            covers.process_image(meta.cover, covers.cover_file(data_dir, book.id))
            book.cover_path = f"{book.id}.jpg"
        except covers.CoverError:
            logger.info("Embedded cover in %s unusable; will try the lookup", filename)
    db.commit()
    result.book = book
    return result


def delete_ebook_file(data_dir: Path, book_id: int, ext: str = "epub") -> None:
    ebook_file(data_dir, book_id, ext).unlink(missing_ok=True)


def store_cover_later(
    sessionmaker: sessionmaker[Session], data_dir: Path, book_id: int, image: bytes
) -> None:
    """Background task: resize an embedded cover and attach it to the book."""
    with sessionmaker() as db:
        if db.get(Book, book_id) is None:  # deleted before the task ran: leave no orphan file
            return
    try:
        covers.process_image(image, covers.cover_file(data_dir, book_id))
    except covers.CoverError:
        return
    with sessionmaker() as db:
        book = db.get(Book, book_id)
        if book is not None and not book.cover_path:
            book.cover_path = f"{book_id}.jpg"
            db.commit()


def download_name(book: Book) -> str:
    """'Title - Author.<ext>', safe for any file system and HTTP header."""
    first_author = book.authors.split(",")[0].strip() if book.authors else ""
    name = f"{book.title} - {first_author}" if first_author else book.title
    name = unicodedata.normalize("NFKC", name)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name)
    name = " ".join(name.split()).strip(" .")[:150] or "ebook"
    return f"{name}.{book.ebook_extension}"


async def enrich_from_lookup(
    sessionmaker: sessionmaker[Session],
    client: httpx.AsyncClient,
    data_dir: Path,
    book_id: int,
    google_api_key: str | None,
) -> None:
    """Background task: fill gaps (subjects, description, pages, cover) from the ISBN lookup.
    Never overwrites what the EPUB already provided."""
    with sessionmaker() as db:
        book = db.get(Book, book_id)
        if book is None or not book.isbn13:
            return
        isbn = book.isbn13
    found = await lookup_isbn(client, isbn, google_api_key)
    if found is None:
        return
    with sessionmaker() as db:
        book = db.get(Book, book_id)
        if book is None:
            return
        if not book.subjects and found.subjects:
            book.subjects = ", ".join(found.subjects)[:2000]
        if not book.description and found.description:
            book.description = found.description
        if not book.pages and found.pages:
            book.pages = found.pages
        if not book.publisher and found.publisher:
            book.publisher = found.publisher[:200]
        if not book.year and found.year:
            book.year = found.year
        cover_url = None
        if not book.cover_path and found.cover_url:
            book.cover_url_source = cover_url = found.cover_url
        db.commit()
    if cover_url:
        await covers.cache_cover(sessionmaker, client, data_dir, book_id, cover_url)


def require_ebook(book: Book) -> None:
    if not book.is_ebook:
        raise UserError("That book isn't an ebook.")
