from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import Base, Book, Genre, Location


def test_migrations_match_models(app: FastAPI) -> None:
    """Fails if a model changed without a matching Alembic migration."""
    with app.state.engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        assert compare_metadata(context, Base.metadata) == []


def test_sqlite_pragmas(db: Session) -> None:
    assert db.execute(text("PRAGMA foreign_keys")).scalar() == 1
    assert db.execute(text("PRAGMA journal_mode")).scalar() == "wal"


def test_location_label() -> None:
    loc = Location(room="Living room", bookcase="Bookcase A", shelf="Shelf 2")
    assert loc.label == "Living room > Bookcase A > Shelf 2"


def test_duplicate_isbn_allowed(db: Session) -> None:
    db.add_all(
        [Book(isbn13="9780141036144", title="1984"), Book(isbn13="9780141036144", title="1984")]
    )
    db.commit()
    assert db.query(Book).count() == 2


def test_deleting_genre_keeps_book(db: Session) -> None:
    genre = Genre(name="Fiction")
    book = Book(title="Dune", genre=genre)
    db.add(book)
    db.commit()
    db.delete(genre)
    db.commit()
    db.refresh(book)
    assert book.genre_id is None
