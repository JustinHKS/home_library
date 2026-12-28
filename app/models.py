"""SQLAlchemy ORM models. Every change here needs an Alembic migration."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Dialect,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware datetimes on SQLite, which has no timezone support.

    Stores UTC and returns aware UTC values. Without this, SQLite hands back naive datetimes and
    comparing them with `utcnow()` raises TypeError.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime; use timezone-aware values (e.g. utcnow())")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, datetime):
            raise TypeError(f"expected datetime from database, got {type(value).__name__}")
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # Set by an admin: whoever signs in to Cloudflare with this address gets this account.
    email: Mapped[str | None] = mapped_column(String(254), unique=True, index=True)
    # Admins can invite people. Users made with the CLI are admins; invited users are not.
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # "Send to Dropbox": each user links their own Dropbox. The refresh token is encrypted
    # with a key derived from SECRET_KEY (services/dropbox.py).
    dropbox_token_enc: Mapped[str | None] = mapped_column(Text)
    dropbox_account: Mapped[str | None] = mapped_column(String(200))  # display name/email
    dropbox_folder: Mapped[str | None] = mapped_column(String(300))  # None → server default


class Invitation(Base):
    """A single-use sign-up link. Only a SHA-256 hash of the token is stored, so the link can
    be shown once, when it's created, and a database leak doesn't expose usable links."""

    __tablename__ = "invitations"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    label: Mapped[str] = mapped_column(String(100), default="")  # who it's for, e.g. "Mum"
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    used_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    created_by: Mapped["User | None"] = relationship(foreign_keys=[created_by_id])
    used_by: Mapped["User | None"] = relationship(foreign_keys=[used_by_id])

    def status(self, now: datetime | None = None) -> str:
        now = now or utcnow()
        if self.used_at:
            return "used"
        if self.revoked_at:
            return "revoked"
        if self.expires_at <= now:
            return "expired"
        return "pending"


class Location(Base):
    __tablename__ = "locations"
    __table_args__ = (UniqueConstraint("room", "bookcase", "shelf"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    room: Mapped[str] = mapped_column(String(100))
    bookcase: Mapped[str] = mapped_column(String(100))
    shelf: Mapped[str] = mapped_column(String(100))

    @property
    def label(self) -> str:
        return " > ".join(part for part in (self.room, self.bookcase, self.shelf) if part)


class Genre(Base):
    __tablename__ = "genres"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    # Comma-separated words matched against Open Library / Google Books subjects.
    keywords: Mapped[str] = mapped_column(Text, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


PHYSICAL = "physical"
EBOOK = "ebook"


class Book(Base):
    __tablename__ = "books"

    id: Mapped[int] = mapped_column(primary_key=True)
    # "physical" (on a shelf) or "ebook" (an EPUB stored in data/ebooks/<id>.epub).
    format: Mapped[str] = mapped_column(
        String(10), default=PHYSICAL, server_default=PHYSICAL, index=True
    )
    # Not unique: owning a second copy is allowed (the UI warns instead).
    isbn13: Mapped[str | None] = mapped_column(String(13), index=True)
    title: Mapped[str] = mapped_column(String(500))
    authors: Mapped[str] = mapped_column(String(500), default="")
    publisher: Mapped[str | None] = mapped_column(String(200))
    year: Mapped[int | None]
    pages: Mapped[int | None]  # from the lookup; lets recommendations honour "short"/"long"
    cover_path: Mapped[str | None] = mapped_column(String(255))
    cover_url_source: Mapped[str | None] = mapped_column(String(1000))
    notes: Mapped[str] = mapped_column(Text, default="")
    # From the ISBN lookup; the recommender (M10) matches on these.
    subjects: Mapped[str] = mapped_column(Text, default="", server_default="")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    genre_id: Mapped[int | None] = mapped_column(ForeignKey("genres.id", ondelete="SET NULL"))
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id", ondelete="SET NULL"))
    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    # Ebook file details (format == "ebook").
    ebook_filename: Mapped[str | None] = mapped_column(String(255))  # original upload name
    ebook_size: Mapped[int | None]
    ebook_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    ebook_ext: Mapped[str | None] = mapped_column(String(8))  # "pdf", "mobi"…; None = "epub"

    @property
    def is_ebook(self) -> bool:
        return self.format == EBOOK

    @property
    def ebook_extension(self) -> str:
        return self.ebook_ext or "epub"

    genre: Mapped[Genre | None] = relationship()
    location: Mapped[Location | None] = relationship()
    added_by: Mapped[User | None] = relationship()
    # Who has it now, if anyone (see Loan). Loaded with the book: the library list shows it.
    current_loan: Mapped["Loan | None"] = relationship(
        primaryjoin="and_(Loan.book_id == Book.id, Loan.returned_at.is_(None))",
        viewonly=True,
        uselist=False,
        lazy="selectin",
    )


class Loan(Base):
    """A physical book taken off its shelf, by a user or lent to a guest (by name).

    The book keeps its usual shelf (`location_id`) while it's out; returning it closes the
    loan and records the shelf it went back to, which may be a different one.
    """

    __tablename__ = "loans"
    # One open loan per book: two people tapping "Take" at once can't both get it.
    __table_args__ = (
        Index(
            "ix_loans_one_open_per_book",
            "book_id",
            unique=True,
            sqlite_where=text("returned_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"), index=True)
    borrower_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    guest_name: Mapped[str] = mapped_column(String(100), default="", server_default="")
    lent_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    from_location_id: Mapped[int | None] = mapped_column(
        ForeignKey("locations.id", ondelete="SET NULL")
    )
    borrowed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    returned_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    returned_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    returned_to_id: Mapped[int | None] = mapped_column(
        ForeignKey("locations.id", ondelete="SET NULL")
    )

    book: Mapped[Book] = relationship()
    borrower: Mapped[User | None] = relationship(foreign_keys=[borrower_id])
    lent_by: Mapped[User | None] = relationship(foreign_keys=[lent_by_id])
    returned_to: Mapped[Location | None] = relationship(foreign_keys=[returned_to_id])

    @property
    def who(self) -> str:
        """Display name of whoever has the book."""
        if self.guest_name:
            return self.guest_name
        return self.borrower.username if self.borrower else "a former user"


class Reading(Base):
    """One user's own notes on a book they read. Private, even from admins, except `feeling`:
    their verdict on the whole book, which every user sees on the book's page with their name.

    They belong to the reader and the book itself, not to a copy in the catalogue: every
    copy (paper or ebook) opens the same notes, and they outlive a deleted copy, which is why
    the title and authors are kept here too. Deleting the user deletes them.
    """

    __tablename__ = "readings"
    __table_args__ = (UniqueConstraint("user_id", "book_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # The copy the notes were started from; empty once that copy is deleted.
    book_id: Mapped[int | None] = mapped_column(
        ForeignKey("books.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str] = mapped_column(String(500))
    authors: Mapped[str] = mapped_column(String(500), default="")
    question: Mapped[str] = mapped_column(Text, default="")  # what they want from the book
    chapter_titles: Mapped[str] = mapped_column(Text, default="")  # one per line, may be empty
    chapter: Mapped[int] = mapped_column(Integer, default=1)  # the one being read now
    feeling: Mapped[str] = mapped_column(Text, default="")  # SHARED with all users; set = finished
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    book: Mapped[Book | None] = relationship()
    user: Mapped[User] = relationship()
    chapter_notes: Mapped[list["ChapterNote"]] = relationship(
        order_by="ChapterNote.number", cascade="all, delete-orphan", passive_deletes=True
    )
    thoughts: Mapped[list["Thought"]] = relationship(
        order_by="Thought.id", cascade="all, delete-orphan", passive_deletes=True
    )

    @property
    def titles(self) -> list[str]:
        return self.chapter_titles.splitlines()

    def chapter_name(self, number: int) -> str:
        titles = self.titles
        return f"{number}. {titles[number - 1]}" if number <= len(titles) else f"Chapter {number}"


class ChapterNote(Base):
    """What the reader recalled at the end of a chapter, or that they skipped it."""

    __tablename__ = "chapter_notes"
    __table_args__ = (UniqueConstraint("reading_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    reading_id: Mapped[int] = mapped_column(ForeignKey("readings.id", ondelete="CASCADE"))
    number: Mapped[int]
    point: Mapped[str] = mapped_column(Text, default="")
    reaction: Mapped[str] = mapped_column(Text, default="")
    to_try: Mapped[str] = mapped_column(Text, default="")
    skipped: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Thought(Base):
    """Something that crossed the reader's mind mid-chapter."""

    __tablename__ = "thoughts"

    id: Mapped[int] = mapped_column(primary_key=True)
    reading_id: Mapped[int] = mapped_column(
        ForeignKey("readings.id", ondelete="CASCADE"), index=True
    )
    chapter: Mapped[int]
    page: Mapped[int | None]
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class RecCandidate(Base):
    """A book we *don't* necessarily own, gathered from Open Library for recommendations.

    Refreshed every couple of weeks (services/recs/pool.py); questions are answered from this
    table, never by calling the internet.
    """

    __tablename__ = "rec_candidates"

    id: Mapped[int] = mapped_column(primary_key=True)
    work_key: Mapped[str] = mapped_column(String(40), unique=True)  # e.g. "/works/OL893415W"
    title: Mapped[str] = mapped_column(String(500))
    authors: Mapped[str] = mapped_column(String(500), default="")
    year: Mapped[int | None]
    pages: Mapped[int | None]
    isbn13: Mapped[str | None] = mapped_column(String(13), index=True)
    cover_url: Mapped[str | None] = mapped_column(String(300))
    subjects: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    rating_avg: Mapped[float | None]
    rating_count: Mapped[int] = mapped_column(Integer, default=0)
    readers: Mapped[int] = mapped_column(Integer, default=0)  # Open Library reading-log count
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Embedding of the text below, as float32 bytes; recomputed when text_hash changes.
    text_hash: Mapped[str | None] = mapped_column(String(64))
    vector: Mapped[bytes | None] = mapped_column(LargeBinary)
    vector_model: Mapped[str | None] = mapped_column(String(100))


class BookVector(Base):
    """Embedding of an owned book's text, for "more like this" and semantic search."""

    __tablename__ = "book_vectors"

    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )
    model: Mapped[str] = mapped_column(String(100))
    text_hash: Mapped[str] = mapped_column(String(64))
    vector: Mapped[bytes] = mapped_column(LargeBinary)
