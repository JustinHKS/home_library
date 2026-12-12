"""Borrowing and returning books, and the shelf suggested on return."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.errors import UserError
from app.models import EBOOK, Book, Genre, Loan, Location, User
from app.services import loans
from app.services.loans import Shelved, rank_shelf
from tests.conftest import get_csrf, login


def _shelf(db: Session, name: str) -> Location:
    loc = Location(room="Upstairs", bookcase=name, shelf="")
    db.add(loc)
    db.commit()
    return loc


def _book(
    db: Session,
    title: str,
    *,
    authors: str = "",
    loc: Location | None = None,
    genre: Genre | None = None,
    format: str = "physical",
) -> Book:
    book = Book(title=title, authors=authors, location=loc, genre=genre, format=format)
    db.add(book)
    db.commit()
    return book


# --- Service -------------------------------------------------------------------------------


def test_borrow_and_return(db: Session, user: User) -> None:
    a1, c2 = _shelf(db, "A1"), _shelf(db, "C2")
    book = _book(db, "Dune", loc=a1)

    loan = loans.borrow(db, book, user)
    assert book.current_loan is loan and loan.who == "alice" and loan.from_location_id == a1.id
    assert book.location_id == a1.id  # it keeps its usual shelf while it's out

    loans.return_book(db, book, user, c2)
    db.refresh(loan)
    assert book.current_loan is None and book.location_id == c2.id
    assert loan.returned_at is not None and loan.returned_to_id == c2.id


def test_lend_to_a_guest(db: Session, user: User) -> None:
    book = _book(db, "Dune")
    loan = loans.borrow(db, book, user, "  Auntie   May ")
    assert loan.who == "Auntie May" and loan.borrower_id is None and loan.lent_by_id == user.id


def test_cannot_borrow_twice_or_an_ebook(db: Session, user: User, member: User) -> None:
    book = _book(db, "Dune")
    loans.borrow(db, book, user)
    with pytest.raises(UserError, match="alice already has"):
        loans.borrow(db, book, member)
    with pytest.raises(UserError, match="eBooks"):
        loans.borrow(db, _book(db, "Epub", format=EBOOK), user)


def test_one_open_loan_per_book_is_enforced_by_the_database(db: Session, user: User) -> None:
    book = _book(db, "Dune")
    loans.borrow(db, book, user)
    db.expire(book)  # a second request that hasn't seen the first loan yet
    book.current_loan = None  # simulate the stale read
    with pytest.raises(UserError, match="just taken"):
        loans.borrow(db, book, user)
    assert db.query(Loan).count() == 1


def test_deleting_a_book_deletes_its_loans(db: Session, user: User) -> None:
    book = _book(db, "Dune")
    loans.borrow(db, book, user)
    db.delete(book)
    db.commit()
    assert db.query(Loan).count() == 0


# --- Shelf suggestion ------------------------------------------------------------------------

LABELS = {1: "A1", 2: "A2", 3: "C2"}


def _rank(
    home: int | None, shelved: list[Shelved], *, author: str = "", genre: int | None = 7
) -> tuple[int, str] | None:
    s = rank_shelf(
        home=home, author=author.lower(), genre_id=genre, genre_name="Finance",
        author_name=author, shelved=shelved, labels=LABELS,
    )  # fmt: skip
    return (s.location_id, s.reason) if s else None


def test_goes_back_where_it_came_from_when_that_still_fits() -> None:
    shelved = [Shelved(1, "", 7), Shelved(1, "", 7), Shelved(2, "", 7), Shelved(2, "", 7)]
    loc, reason = _rank(1, shelved) or (0, "")
    assert loc == 1 and reason == "That's where it came from, with 2 other Finance books."


def test_follows_its_genre_after_a_reshuffle() -> None:
    shelved = [Shelved(1, "", 3), Shelved(2, "", 7), Shelved(2, "", 7)]
    loc, reason = _rank(1, shelved) or (0, "")
    assert loc == 2
    assert reason == "With 2 other Finance books. It used to be on A1."


def test_same_author_beats_same_genre() -> None:
    shelved = [Shelved(1, "", 7), Shelved(1, "", 7), Shelved(1, "", 7), Shelved(3, "kiyosaki", 9)]
    loc, reason = _rank(None, shelved, author="Kiyosaki") or (0, "")
    assert loc == 3 and reason.startswith("Next to 1 other book by Kiyosaki")


def test_deleted_shelf_or_no_shelf() -> None:
    shelved = [Shelved(2, "", 7)]
    assert _rank(99, shelved) == (2, "With 1 other Finance book.")  # 99 was deleted
    assert _rank(None, [], genre=None) is None  # nothing to go on: the user picks


def test_unknown_book_goes_home() -> None:
    assert _rank(1, [Shelved(2, "", 3)], genre=None) == (1, "That's where it came from.")


def test_suggest_shelf_ignores_ebooks_and_empty_shelves(db: Session, user: User) -> None:
    a1, a2, empty = _shelf(db, "A1"), _shelf(db, "A2"), _shelf(db, "C3")
    money = Genre(name="Finance", keywords="money")
    db.add(money)
    book = _book(db, "Rich Dad", authors="Robert Kiyosaki", genre=money)  # no shelf yet
    _book(db, "Cashflow", authors="Robert Kiyosaki", loc=a2)
    _book(db, "Ebook copy", authors="Robert Kiyosaki", format=EBOOK)
    _book(db, "Other", genre=money, loc=a1)
    s = loans.suggest_shelf(db, book, [a1, a2, empty])
    assert s is not None and s.location_id == a2.id and "by Robert Kiyosaki" in s.reason


# --- Web ------------------------------------------------------------------------------------


def test_take_and_return_through_the_pages(auth_client: TestClient, db: Session) -> None:
    a1, a2 = _shelf(db, "A1"), _shelf(db, "A2")
    money = Genre(name="Finance", keywords="money")
    db.add(money)
    book = _book(db, "The Psychology of Money", genre=money, loc=a1)
    _book(db, "Rich Dad", genre=money, loc=a2)
    _book(db, "Intelligent Investor", genre=money, loc=a2)

    token = get_csrf(auth_client, f"/books/{book.id}")
    r = auth_client.post(f"/books/{book.id}/borrow", data={"csrf_token": token})
    assert r.status_code == 200 and "marked as with you" in r.text and "Return it" in r.text
    assert "With you" in auth_client.get("/library").text
    assert "The Psychology of Money" in auth_client.get("/loans").text

    page = auth_client.get(f"/books/{book.id}/return").text
    assert "Upstairs &gt; A2" in page and "With 2 other Finance books" in page

    r = auth_client.post(
        f"/books/{book.id}/return", data={"csrf_token": token, "location_id": str(a2.id)}
    )
    assert r.status_code == 200 and "It goes on Upstairs &gt; A2" in r.text
    db.refresh(book)
    assert book.location_id == a2.id and book.current_loan is None
    assert "back" in auth_client.get("/loans").text  # under "Recently returned"


def test_lend_to_guest_page(auth_client: TestClient, db: Session) -> None:
    book = _book(db, "Dune")
    token = get_csrf(auth_client, f"/books/{book.id}")
    r = auth_client.post(
        f"/books/{book.id}/borrow", data={"csrf_token": token, "guest_name": "Sam"}
    )
    assert "Lent to Sam" in r.text and "Sam · since" in r.text


def test_return_rejects_a_bad_shelf(auth_client: TestClient, db: Session, user: User) -> None:
    book = _book(db, "Dune")
    loans.borrow(db, book, user)
    token = get_csrf(auth_client, f"/books/{book.id}")
    r = auth_client.post(
        f"/books/{book.id}/return", data={"csrf_token": token, "location_id": "999"}
    )
    assert r.status_code == 400 and "Choose a shelf" in r.text
    assert book.current_loan is not None


def test_borrow_needs_csrf_and_login(client: TestClient, db: Session, member: User) -> None:
    book = _book(db, "Dune")
    r = client.post(f"/books/{book.id}/borrow", follow_redirects=False)
    assert r.status_code in (303, 401, 403)
    login(client, "bob")
    r = client.post(f"/books/{book.id}/borrow", data={"csrf_token": "wrong"})
    assert r.status_code == 403
    assert db.query(Loan).count() == 0


def test_members_can_borrow_and_return(client: TestClient, db: Session, member: User) -> None:
    book = _book(db, "Dune")
    login(client, "bob")
    token = get_csrf(client, f"/books/{book.id}")
    client.post(f"/books/{book.id}/borrow", data={"csrf_token": token})
    client.post(f"/books/{book.id}/return", data={"csrf_token": token, "location_id": ""})
    loan = db.query(Loan).one()
    assert loan.borrower_id == member.id and loan.returned_by_id == member.id


def test_ebook_page_has_no_take_button(auth_client: TestClient, db: Session) -> None:
    book = _book(db, "Epub", format=EBOOK)
    assert "Take this book" not in auth_client.get(f"/books/{book.id}").text


def test_stale_return_page_cannot_close_a_newer_loan(db: Session, user: User, member: User) -> None:
    book = _book(db, "Dune")
    first = loans.borrow(db, book, user)
    loans.return_book(db, book, user, None, first.id)
    second = loans.borrow(db, book, member)
    with pytest.raises(UserError, match="taken again"):
        loans.return_book(db, book, user, None, first.id)  # the old page's loan id
    db.refresh(book)
    assert book.current_loan is not None and book.current_loan.id == second.id


def test_lending_needs_a_name(db: Session, user: User) -> None:
    book = _book(db, "Dune")
    with pytest.raises(UserError, match="name"):
        loans.borrow(db, book, user, "   ", lend=True)
    assert book.current_loan is None


def test_return_page_carries_the_loan_id(auth_client: TestClient, db: Session, user: User) -> None:
    book = _book(db, "Dune")
    loan = loans.borrow(db, book, user)
    page = auth_client.get(f"/books/{book.id}/return").text
    assert f'name="loan_id" value="{loan.id}"' in page
