"""Physical locations: room > bookcase > shelf."""

import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import UserError
from app.models import Book, Location

MAX_BULK_SHELVES = 30


def _natural_key(text: str) -> list[int | str]:
    """Sort "Shelf 2" before "Shelf 10"."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


def sort_key(loc: Location) -> tuple[list[int | str], ...]:
    return (_natural_key(loc.room), _natural_key(loc.bookcase), _natural_key(loc.shelf))


def list_locations(db: Session) -> list[Location]:
    return sorted(db.scalars(select(Location)), key=sort_key)


def book_counts(db: Session) -> dict[int, int]:
    rows = db.execute(
        select(Book.location_id, func.count())
        .where(Book.location_id.is_not(None))
        .group_by(Book.location_id)
    )
    return {loc_id: count for loc_id, count in rows if loc_id is not None}


def _clean(room: str, bookcase: str, shelf: str) -> tuple[str, str, str]:
    room, bookcase, shelf = (" ".join(v.split())[:100] for v in (room, bookcase, shelf))
    if not room:
        raise UserError("Room is required.")
    if shelf and not bookcase:
        raise UserError("Add a bookcase for this shelf, or leave the shelf empty.")
    return room, bookcase, shelf


def _exists(
    db: Session, room: str, bookcase: str, shelf: str, exclude_id: int | None = None
) -> bool:
    query = select(Location.id).where(
        func.lower(Location.room) == room.lower(),
        func.lower(Location.bookcase) == bookcase.lower(),
        func.lower(Location.shelf) == shelf.lower(),
    )
    if exclude_id is not None:
        query = query.where(Location.id != exclude_id)
    return db.scalar(query) is not None


def create_location(db: Session, room: str, bookcase: str = "", shelf: str = "") -> Location:
    room, bookcase, shelf = _clean(room, bookcase, shelf)
    if _exists(db, room, bookcase, shelf):
        raise UserError(
            f"'{Location(room=room, bookcase=bookcase, shelf=shelf).label}' already exists."
        )
    location = Location(room=room, bookcase=bookcase, shelf=shelf)
    db.add(location)
    db.commit()
    return location


def create_bookcase_shelves(db: Session, room: str, bookcase: str, count: int) -> list[Location]:
    """Create "Shelf 1".."Shelf N" in one go, skipping any that already exist."""
    if not 1 <= count <= MAX_BULK_SHELVES:
        raise UserError(f"Number of shelves must be between 1 and {MAX_BULK_SHELVES}.")
    room, bookcase, _ = _clean(room, bookcase, "")
    if not bookcase:
        raise UserError("Give the bookcase a name to add numbered shelves.")
    created = []
    for n in range(1, count + 1):
        shelf = f"Shelf {n}"
        if not _exists(db, room, bookcase, shelf):
            location = Location(room=room, bookcase=bookcase, shelf=shelf)
            db.add(location)
            created.append(location)
    db.commit()
    return created


def update_location(db: Session, location: Location, room: str, bookcase: str, shelf: str) -> None:
    room, bookcase, shelf = _clean(room, bookcase, shelf)
    if _exists(db, room, bookcase, shelf, exclude_id=location.id):
        raise UserError("Another location already has that name.")
    location.room, location.bookcase, location.shelf = room, bookcase, shelf
    db.commit()


def delete_location(db: Session, location: Location) -> None:
    """Books on this shelf are kept; their location becomes empty (ON DELETE SET NULL)."""
    db.delete(location)
    db.commit()
