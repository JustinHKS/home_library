"""Books: validation, create/update/delete, duplicate detection and search."""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import ColumnElement, Select, func, or_, select, update
from sqlalchemy.orm import Session, joinedload

from app.errors import UserError
from app.models import EBOOK, PHYSICAL, Book, Genre, Location, Reading, User
from app.services.isbn import to_isbn13

PER_PAGE = 24
SORTS = {
    "recent": (Book.added_at.desc(), Book.id.desc()),
    "title": (func.lower(Book.title), Book.id),
    "author": (func.lower(Book.authors), func.lower(Book.title)),
}
NONE = "none"  # filter value meaning "books without a genre/location"
_ID = re.compile(r"[0-9]{1,18}")  # ASCII digits only, small enough for a SQLite INTEGER


def parse_id(raw: str | None) -> int | None:
    """An id from a form/query string, or None. `str.isdigit()` accepts "²" (int() then fails)
    and unbounded lengths (SQLite then overflows), so match plain ASCII digits instead."""
    return int(raw) if raw and _ID.fullmatch(raw) else None


class BookValidationError(UserError):
    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("; ".join(errors.values()))
        self.errors = errors


@dataclass
class BookData:
    title: str
    authors: str = ""
    isbn13: str | None = None
    publisher: str | None = None
    year: int | None = None
    genre_id: int | None = None
    location_id: int | None = None
    notes: str = ""
    cover_url: str | None = None
    subjects: str = ""
    description: str = ""
    pages: int | None = None


def _text(value: str | None, limit: int) -> str:
    return " ".join((value or "").split())[:limit]


def normalize_authors(raw: str) -> str:
    """'Orwell, George ; ' style input → 'George Orwell' is too clever; just tidy separators."""
    parts = [_text(p, 200) for p in raw.replace(";", ",").split(",")]
    return ", ".join(p for p in parts if p)[:500]


def _optional_id(raw: str | None, db: Session, model: type[Genre] | type[Location]) -> int | None:
    if not raw:
        return None
    item_id = parse_id(raw)
    if item_id is None or db.get(model, item_id) is None:
        raise UserError("invalid")
    return item_id


def _pages(raw: str | None) -> int | None:
    value = parse_id(raw)
    return value if value is not None and 10 <= value <= 10_000 else None


def parse_book_form(db: Session, form: Mapping[str, str]) -> BookData:
    """Validate raw form fields. Raises BookValidationError with per-field messages."""
    errors: dict[str, str] = {}
    title = _text(form.get("title"), 500)
    if not title:
        errors["title"] = "Title is required."

    isbn13 = None
    if raw_isbn := (form.get("isbn") or "").strip():
        isbn13 = to_isbn13(raw_isbn)
        if isbn13 is None:
            errors["isbn"] = "That isn't a valid ISBN-10 or ISBN-13."

    year = None
    if raw_year := (form.get("year") or "").strip():
        if not re.fullmatch(r"[0-9]{1,4}", raw_year) or not (
            1 <= int(raw_year) <= date.today().year + 1
        ):
            errors["year"] = "Year must be a number like 1984."
        else:
            year = int(raw_year)

    genre_id = location_id = None
    try:
        genre_id = _optional_id(form.get("genre_id"), db, Genre)
    except UserError:
        errors["genre_id"] = "Pick a genre from the list."
    try:
        location_id = _optional_id(form.get("location_id"), db, Location)
    except UserError:
        errors["location_id"] = "Pick a location from the list."

    notes = (form.get("notes") or "").strip()
    if len(notes) > 5000:
        errors["notes"] = "Notes can be at most 5000 characters."

    if errors:
        raise BookValidationError(errors)
    return BookData(
        title=title,
        authors=normalize_authors(form.get("authors") or ""),
        isbn13=isbn13,
        publisher=_text(form.get("publisher"), 200) or None,
        year=year,
        genre_id=genre_id,
        location_id=location_id,
        notes=notes,
        cover_url=(form.get("cover_url") or "").strip()[:1000] or None,
        subjects=_text(form.get("subjects"), 2000),
        description=(form.get("description") or "").strip()[:5000],
        pages=_pages(form.get("pages")),
    )


def _apply(book: Book, data: BookData) -> None:
    book.title = data.title
    book.authors = data.authors
    book.isbn13 = data.isbn13
    book.publisher = data.publisher
    book.year = data.year
    book.genre_id = data.genre_id
    book.location_id = data.location_id
    book.notes = data.notes
    if data.cover_url:
        book.cover_url_source = data.cover_url
    if data.subjects:
        book.subjects = data.subjects
    if data.description:
        book.description = data.description
    if data.pages:
        book.pages = data.pages


def create_book(db: Session, data: BookData, added_by: User | None) -> Book:
    book = Book(added_by=added_by)
    _apply(book, data)
    db.add(book)
    db.commit()
    return book


def update_book(db: Session, book: Book, data: BookData) -> None:
    _apply(book, data)
    # Reading notes keep their own title and authors (they outlive the book): correct those too.
    db.execute(
        update(Reading)
        .where(Reading.book_id == book.id)
        .values(title=book.title, authors=book.authors, updated_at=Reading.updated_at)
    )
    db.commit()


def delete_book(db: Session, book: Book) -> None:
    db.delete(book)
    db.commit()


def get_book(db: Session, book_id: int) -> Book | None:
    return db.scalar(
        select(Book)
        .options(joinedload(Book.genre), joinedload(Book.location), joinedload(Book.added_by))
        .where(Book.id == book_id)
    )


def find_copies(db: Session, isbn13: str | None, exclude_id: int | None = None) -> list[Book]:
    """Other books with the same ISBN (to warn about duplicates; adding is still allowed)."""
    if not isbn13:
        return []
    query = select(Book).options(joinedload(Book.location)).where(Book.isbn13 == isbn13)
    if exclude_id is not None:
        query = query.where(Book.id != exclude_id)
    return list(db.scalars(query.order_by(Book.added_at)))


@dataclass
class Filters:
    q: str = ""
    genre: str = ""  # a genre id, NONE, or "" for all
    location: str = ""  # a location id, NONE, or ""
    format: str = ""  # "physical", "ebook" or "" for both
    sort: str = "recent"
    page: int = 1

    @property
    def active(self) -> bool:
        return bool(self.q or self.genre or self.location or self.format)


@dataclass
class Page:
    items: list[Book]
    total: int
    page: int
    per_page: int
    filters: Filters = field(default_factory=Filters)

    @property
    def pages(self) -> int:
        return max(1, math.ceil(self.total / self.per_page))


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def filtered_query(filters: Filters) -> Select[Book]:
    query = select(Book)
    if filters.q:
        for word in filters.q.split()[:8]:
            # Typing an ISBN with dashes still finds the book.
            isbn = to_isbn13(word)
            pattern = f"%{_escape_like(word)}%"
            conditions: list[ColumnElement[bool]] = [
                Book.title.ilike(pattern, escape="\\"),
                Book.authors.ilike(pattern, escape="\\"),
                Book.isbn13.ilike(pattern, escape="\\"),
                Book.publisher.ilike(pattern, escape="\\"),
            ]
            if isbn:
                conditions.append(Book.isbn13 == isbn)
            query = query.where(or_(*conditions))
    if filters.format in (PHYSICAL, EBOOK):
        query = query.where(Book.format == filters.format)
    for column, value in ((Book.genre_id, filters.genre), (Book.location_id, filters.location)):
        if value == NONE:
            query = query.where(column.is_(None))
        elif (value_id := parse_id(value)) is not None:
            query = query.where(column == value_id)
    return query


def search(db: Session, filters: Filters, per_page: int = PER_PAGE) -> Page:
    query = filtered_query(filters)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    page_count = max(1, math.ceil(total / per_page))
    page = min(max(1, filters.page), page_count)
    order = SORTS.get(filters.sort, SORTS["recent"])
    items = db.scalars(
        query.options(joinedload(Book.genre), joinedload(Book.location))
        .order_by(*order)
        .limit(per_page)
        .offset((page - 1) * per_page)
    )
    filters.page = page
    return Page(items=list(items), total=total, page=page, per_page=per_page, filters=filters)


def count_books(db: Session) -> int:
    return db.scalar(select(func.count(Book.id))) or 0
