"""Cover images: download from lookup sources or accept an uploaded photo, then store a
resized JPEG at <DATA_DIR>/covers/<book_id>.jpg.

Downloads are guarded against SSRF: the URL comes from a hidden form field, so a user could
point it anywhere (e.g. a router admin page on the home network). Only HTTPS URLs on known
cover hosts are fetched, every redirect hop is re-checked, and the response size is capped.
"""

import io
import logging
import os
import secrets
import tempfile
import warnings
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import anyio
import httpx
from PIL import Image, ImageOps
from sqlalchemy.orm import Session, sessionmaker

from app.errors import UserError
from app.models import Book

logger = logging.getLogger(__name__)

ALLOWED_HOST_SUFFIXES = (
    "covers.openlibrary.org",
    "archive.org",  # Open Library sometimes redirects covers to archive.org storage
    "books.google.com",
    "googleusercontent.com",
)
MAX_DOWNLOAD_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_BYTES = 12 * 1024 * 1024  # phone photos are large before resizing
MAX_PIXELS = 40_000_000  # refuse "decompression bombs" (tiny files, huge images)
MAX_REDIRECTS = 3
MIN_SIDE = 40  # Open Library serves a 1x1 placeholder for unknown covers
COVER_SIZE = (600, 900)
JPEG_QUALITY = 85


class CoverError(UserError):
    """The image can't be used as a cover (message is safe to show)."""


def cover_dir(data_dir: Path) -> Path:
    path = data_dir / "covers"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cover_file(data_dir: Path, book_id: int) -> Path:
    return cover_dir(data_dir) / f"{book_id}.jpg"


def is_allowed_url(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        return False
    return any(host == s or host.endswith("." + s) for s in ALLOWED_HOST_SUFFIXES)


def process_image(data: bytes, dest: Path) -> None:
    """Validate, normalise and save `data` as a resized JPEG at `dest` (atomically)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as img:
                if img.width * img.height > MAX_PIXELS:
                    raise CoverError("That image is too large.")
                img.load()
                image = ImageOps.exif_transpose(img)  # phone photos are often rotated
    except CoverError:
        raise
    except (OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise CoverError("That file isn't an image we can read.") from None

    if min(image.size) < MIN_SIDE:
        raise CoverError("That image is too small to be a cover.")
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image, mask=image.getchannel("A"))
        image = background
    elif image.mode != "RGB":
        image = image.convert("RGB")
    image.thumbnail(COVER_SIZE, Image.Resampling.LANCZOS)

    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            image.save(fh, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
        os.chmod(tmp, 0o644)  # mkstemp creates 0600; backups may run as another user
        os.replace(tmp, dest)  # readers never see a half-written file
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


async def download(client: httpx.AsyncClient, url: str) -> bytes:
    """Fetch an image from an allowed host, following (and re-checking) redirects."""
    for _ in range(MAX_REDIRECTS + 1):
        if not is_allowed_url(url):
            raise CoverError("Cover URL is not from a known cover source.")
        async with client.stream("GET", url, follow_redirects=False) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers.get("location", ""))
                continue
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if not content_type.startswith("image/"):
                raise CoverError("Cover URL did not return an image.")
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise CoverError("Cover image is too large.")
                chunks.append(chunk)
            return b"".join(chunks)
    raise CoverError("Too many redirects.")


async def fetch_and_store(client: httpx.AsyncClient, url: str, dest: Path) -> bool:
    """Download and store a cover. Returns False (and logs) on any failure."""
    try:
        data = await download(client, url)
        await anyio.to_thread.run_sync(process_image, data, dest)  # Pillow is CPU-bound
    except (CoverError, httpx.HTTPError) as exc:
        logger.info("Cover download failed for %s: %s", url, exc)
        return False
    return True


def delete_cover(data_dir: Path, book_id: int) -> None:
    (data_dir / "covers" / f"{book_id}.jpg").unlink(missing_ok=True)


async def cache_cover(
    sessionmaker: sessionmaker[Session],
    client: httpx.AsyncClient,
    data_dir: Path,
    book_id: int,
    url: str,
) -> bool:
    """Background task: download a book's cover and record it. Safe if the book was deleted
    or its cover changed meanwhile."""
    dest = cover_file(data_dir, book_id)
    # Download to a side file and only move it into place once we know the book still wants
    # this URL; otherwise a slow download could overwrite a photo uploaded meanwhile.
    part = dest.with_name(f"{book_id}.{secrets.token_hex(4)}.part")
    try:
        if not await fetch_and_store(client, url, part):
            return False
        with sessionmaker() as db:
            book = db.get(Book, book_id)
            # Deleted, or cover replaced/removed while we were downloading.
            if book is None or book.cover_url_source != url:
                return False
            os.replace(part, dest)
            book.cover_path = dest.name
            db.commit()
    finally:
        part.unlink(missing_ok=True)
    return True


def store_upload(db: Session, data_dir: Path, book: Book, data: bytes) -> None:
    """Save an uploaded cover photo for `book`. Raises CoverError if it's unusable."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise CoverError("That photo is too large (max 12 MB).")
    dest = cover_file(data_dir, book.id)
    process_image(data, dest)
    book.cover_path = dest.name
    book.cover_url_source = None  # an uploaded photo wins over any looked-up URL
    db.commit()


def remove_cover(db: Session, data_dir: Path, book: Book) -> None:
    delete_cover(data_dir, book.id)
    book.cover_path = None
    book.cover_url_source = None
    db.commit()
