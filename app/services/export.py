"""CSV export of the library (or the current search/filter)."""

import csv
import io
from collections.abc import Iterator

from sqlalchemy.orm import Session, joinedload

from app.models import Book
from app.services.books import Filters, filtered_query

COLUMNS = [
    "id", "format", "isbn13", "title", "authors", "publisher", "year", "genre", "location",
    "room", "bookcase", "shelf", "notes", "added_by", "added_at",
]  # fmt: skip

# Spreadsheet apps run cells starting with these as formulas ("CSV injection"). Prefixing an
# apostrophe makes Excel/Sheets/Numbers show the text as-is.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: object) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def _row(book: Book) -> list[str]:
    loc = book.location
    values: list[object] = [
        book.id,
        book.format,
        book.isbn13,
        book.title,
        book.authors,
        book.publisher,
        book.year,
        book.genre.name if book.genre else "",
        "eBook" if book.is_ebook else (loc.label if loc else ""),
        loc.room if loc else "",
        loc.bookcase if loc else "",
        loc.shelf if loc else "",
        book.notes,
        book.added_by.username if book.added_by else "",
        book.added_at.isoformat(timespec="seconds"),
    ]
    return [safe_cell(v) for v in values]


def iter_csv(db: Session, filters: Filters) -> Iterator[str]:
    """Yield the CSV in chunks so large libraries stream instead of building in memory."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    buffer.write("﻿")  # UTF-8 BOM: Excel otherwise mangles accented characters
    writer.writerow(COLUMNS)
    query = (
        filtered_query(filters)
        .options(joinedload(Book.genre), joinedload(Book.location), joinedload(Book.added_by))
        .order_by(Book.title, Book.id)
        .execution_options(yield_per=200)
    )
    for i, book in enumerate(db.scalars(query), start=1):
        writer.writerow(_row(book))
        if i % 200 == 0:
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()
    yield buffer.getvalue()
