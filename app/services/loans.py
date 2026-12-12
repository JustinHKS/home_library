"""Borrowing books off the shelves, and where to put them back.

A loan records who has a physical book: a user, or a guest by name. The book keeps its
usual shelf while it's out. When it comes back, `suggest_shelf` says where it belongs now:
usually where it came from, unless the shelves have been rearranged since.
"""

from collections import Counter
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.errors import UserError
from app.models import PHYSICAL, Book, Loan, Location, User, utcnow

MAX_GUEST_NAME = 100


def borrow(
    db: Session, book: Book, user: User, guest_name: str = "", *, lend: bool = False
) -> Loan:
    """Mark `book` as taken: by `user`, or by a guest that `user` lends it to.

    `lend` says the "Lend it" form was used, so a blank name is an error rather than
    quietly marking the book as with `user`."""
    if book.is_ebook:
        raise UserError("eBooks can't be borrowed: download them instead.")
    if book.current_loan is not None:
        raise UserError(f"{book.current_loan.who} already has this book.")
    guest = " ".join(guest_name.split())[:MAX_GUEST_NAME]
    if lend and not guest:
        raise UserError("Enter the name of the person you're lending it to.")
    loan = Loan(
        book_id=book.id,
        borrower_id=None if guest else user.id,
        guest_name=guest,
        lent_by_id=user.id,
        from_location_id=book.location_id,
    )
    db.add(loan)
    try:
        db.commit()
    except IntegrityError:  # someone else took it a moment ago (one open loan per book)
        db.rollback()
        raise UserError("Someone else has just taken this book.") from None
    db.refresh(book)
    return loan


def return_book(
    db: Session, book: Book, user: User, location: Location | None, loan_id: int | None = None
) -> Loan:
    """Close the book's open loan and put it on `location` (its shelf from now on).

    `loan_id` is the loan the return page was showing: if the book has been returned (and
    perhaps taken again) since, a stale page must not close somebody else's loan.
    """
    loan = book.current_loan
    if loan is None:
        raise UserError("This book isn't borrowed.")
    if loan_id is not None and loan.id != loan_id:
        raise UserError("This book was returned and taken again since you opened that page.")
    # Only close it if it's still open: two people tapping "Returned" at once can't both win.
    closed = db.execute(
        update(Loan)
        .where(Loan.id == loan.id, Loan.returned_at.is_(None))
        .values(
            returned_at=utcnow(),
            returned_by_id=user.id,
            returned_to_id=location.id if location else None,
        )
        .execution_options(synchronize_session=False)
    )
    if closed.rowcount != 1:  # type: ignore[attr-defined]
        db.rollback()
        raise UserError("Someone has just returned this book.")
    book.location_id = location.id if location else None
    db.commit()
    db.refresh(loan)
    db.refresh(book)
    return loan


def open_loans(db: Session) -> list[Loan]:
    """Books that are out right now, longest-borrowed first."""
    return list(
        db.scalars(
            select(Loan)
            .where(Loan.returned_at.is_(None))
            .options(joinedload(Loan.book), joinedload(Loan.borrower))
            .order_by(Loan.borrowed_at)
        )
    )


def recent_returns(db: Session, limit: int = 10) -> list[Loan]:
    return list(
        db.scalars(
            select(Loan)
            .where(Loan.returned_at.is_not(None))
            .options(joinedload(Loan.book), joinedload(Loan.borrower), joinedload(Loan.returned_to))
            .order_by(Loan.returned_at.desc())
            .limit(limit)
        )
    )


# --- Where does it go back? -----------------------------------------------------------------


@dataclass(frozen=True)
class Shelved:
    """A book already on a shelf, as far as the suggestion cares."""

    location_id: int
    first_author: str  # lowercased; "" if unknown
    genre_id: int | None


@dataclass(frozen=True)
class ShelfSuggestion:
    location_id: int
    reason: str
    came_from: bool  # it's the shelf the book was taken from


def first_author(authors: str) -> str:
    return " ".join(authors.split(",")[0].split()).lower()


def rank_shelf(
    *,
    home: int | None,
    author: str,
    genre_id: int | None,
    genre_name: str,
    author_name: str,
    shelved: list[Shelved],
    labels: dict[int, str],
) -> ShelfSuggestion | None:
    """Pick a shelf for a returned book from where similar books sit now.

    1. Its own shelf, if that still suits it: it holds books by the same author or in the
       same genre, or there's nothing to compare (no genre, no author).
    2. Otherwise the shelf with the most books by the same author, then the most books in
       the same genre (ties go to its own shelf, then to the label order).
    3. Otherwise its own shelf anyway. With no shelf at all, there is no suggestion.
    Empty shelves are never suggested: nothing says what belongs on them.
    """
    if home is not None and home not in labels:
        home = None  # the shelf was deleted while the book was out
    same_author: Counter[int] = Counter()
    same_genre: Counter[int] = Counter()
    for other in shelved:
        if author and other.first_author == author:
            same_author[other.location_id] += 1
        if genre_id is not None and other.genre_id == genre_id:
            same_genre[other.location_id] += 1

    def company(loc: int) -> str:
        if same_author[loc]:
            n = same_author[loc]
            return f"next to {n} other book{'s' if n > 1 else ''} by {author_name}"
        if same_genre[loc]:
            n = same_genre[loc]
            return f"with {n} other {genre_name} book{'s' if n > 1 else ''}"
        return ""

    if home is not None and (same_author[home] or same_genre[home] or not (author or genre_id)):
        detail = company(home)
        reason = "That's where it came from" + (f", {detail}." if detail else ".")
        return ShelfSuggestion(home, reason, came_from=True)

    candidates = [loc for loc in labels if same_author[loc] or same_genre[loc]]
    if candidates:
        order = list(labels)
        best = max(
            candidates,
            key=lambda loc: (same_author[loc], same_genre[loc], loc == home, -order.index(loc)),
        )
        reason = company(best)
        reason = reason[0].upper() + reason[1:] + "."
        if home is not None:
            reason += f" It used to be on {labels[home]}."
        return ShelfSuggestion(best, reason, came_from=best == home)

    if home is not None:
        return ShelfSuggestion(home, "That's where it came from.", came_from=True)
    return None


def suggest_shelf(db: Session, book: Book, locations: list[Location]) -> ShelfSuggestion | None:
    """Where `book` should go back to, given how the shelves look now.

    `locations` is the list to choose from, in display order (labels for the reason)."""
    rows = db.execute(
        select(Book.location_id, Book.authors, Book.genre_id).where(
            Book.format == PHYSICAL, Book.location_id.is_not(None), Book.id != book.id
        )
    )
    shelved = [
        Shelved(loc, first_author(authors or ""), genre)
        for loc, authors, genre in rows
        if loc is not None
    ]
    occupied = {s.location_id for s in shelved}
    labels = {loc.id: loc.label for loc in locations if loc.id in occupied}
    if book.location_id is not None and book.location_id not in labels:
        # Its own shelf may be empty now (everything else moved); it still counts as home.
        labels.update({loc.id: loc.label for loc in locations if loc.id == book.location_id})
    return rank_shelf(
        home=book.location_id,
        author=first_author(book.authors),
        genre_id=book.genre_id,
        genre_name=book.genre.name if book.genre else "",
        author_name=book.authors.split(",")[0].strip(),
        shelved=shelved,
        labels=labels,
    )
