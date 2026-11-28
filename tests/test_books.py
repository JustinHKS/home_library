from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Book, User, utcnow
from app.services import books, genres, locations
from tests.conftest import get_csrf

# --- Validation ------------------------------------------------------------------------------


def test_parse_minimal(db: Session) -> None:
    data = books.parse_book_form(db, {"title": "  Dune  "})
    assert data.title == "Dune"
    assert data.isbn13 is None and data.year is None


def test_parse_full(db: Session) -> None:
    genre = genres.create_genre(db, "Sci-Fi")
    loc = locations.create_location(db, "Study", "A", "1")
    data = books.parse_book_form(
        db,
        {
            "title": "Dune",
            "authors": "Frank Herbert;  ",
            "isbn": "0-441-17271-7",
            "year": "1965",
            "genre_id": str(genre.id),
            "location_id": str(loc.id),
            "notes": "Signed",
        },
    )
    assert data.authors == "Frank Herbert"
    assert data.isbn13 == "9780441172719"
    assert (data.year, data.genre_id, data.location_id) == (1965, genre.id, loc.id)


def test_parse_collects_field_errors(db: Session) -> None:
    with pytest.raises(books.BookValidationError) as exc:
        books.parse_book_form(
            db, {"title": "", "isbn": "123", "year": "19x5", "genre_id": "999", "location_id": "x"}
        )
    assert set(exc.value.errors) == {"title", "isbn", "year", "genre_id", "location_id"}


def test_year_upper_bound(db: Session) -> None:
    with pytest.raises(books.BookValidationError):
        books.parse_book_form(db, {"title": "Future", "year": "3000"})


# --- CRUD, copies, search --------------------------------------------------------------------


def _book(db: Session, title: str, **fields: object) -> Book:
    book = Book(title=title, **fields)
    db.add(book)
    db.commit()
    return book


def test_find_copies(db: Session) -> None:
    first = _book(db, "1984", isbn13="9780141036144")
    second = _book(db, "1984", isbn13="9780141036144")
    assert [b.id for b in books.find_copies(db, "9780141036144")] == [first.id, second.id]
    assert [b.id for b in books.find_copies(db, "9780141036144", exclude_id=first.id)] == [
        second.id
    ]
    assert books.find_copies(db, None) == []


def test_search_matches_title_author_isbn(db: Session) -> None:
    _book(db, "Dune", authors="Frank Herbert", isbn13="9780441172719")
    _book(db, "Emma", authors="Jane Austen")
    for q in ("dune", "HERBERT", "9780441172719", "0-441-17271-7", "dune herbert"):
        assert [b.title for b in books.search(db, books.Filters(q=q)).items] == ["Dune"], q
    assert books.search(db, books.Filters(q="dune austen")).total == 0


def test_search_escapes_like_wildcards(db: Session) -> None:
    _book(db, "100% Real")
    _book(db, "Plain")
    assert [b.title for b in books.search(db, books.Filters(q="%")).items] == ["100% Real"]
    assert books.search(db, books.Filters(q="_")).total == 0


def test_filters_and_none(db: Session) -> None:
    genre = genres.create_genre(db, "Poetry")
    loc = locations.create_location(db, "Study")
    _book(db, "A", genre=genre, location=loc)
    _book(db, "B", genre=genre)
    _book(db, "C")
    assert books.search(db, books.Filters(genre=str(genre.id))).total == 2
    assert books.search(db, books.Filters(location=str(loc.id))).total == 1
    assert [
        b.title for b in books.search(db, books.Filters(location="none", sort="title")).items
    ] == [
        "B",
        "C",
    ]
    assert [b.title for b in books.search(db, books.Filters(genre="none")).items] == ["C"]


def test_sort_and_paginate(db: Session) -> None:
    now = utcnow()
    for i, title in enumerate(["b", "C", "a"]):
        _book(db, title, added_at=now + timedelta(minutes=i))
    recent = books.search(db, books.Filters(sort="recent"))
    assert [b.title for b in recent.items] == ["a", "C", "b"]
    by_title = books.search(db, books.Filters(sort="title"))
    assert [b.title for b in by_title.items] == ["a", "b", "C"]
    page2 = books.search(db, books.Filters(sort="title", page=2), per_page=2)
    assert [b.title for b in page2.items] == ["C"] and page2.pages == 2
    clamped = books.search(db, books.Filters(page=99), per_page=2)
    assert clamped.page == 2


# --- Web -------------------------------------------------------------------------------------


def _form(token: str, **fields: str) -> dict[str, str]:
    return {"csrf_token": token, **fields}


def test_empty_library_page(auth_client: TestClient) -> None:
    page = auth_client.get("/library")
    assert "Your library is empty" in page.text


def test_add_book_flow(auth_client: TestClient, db: Session, user: User) -> None:
    loc = locations.create_location(db, "Study", "A", "1")
    token = get_csrf(auth_client, "/books/new")
    response = auth_client.post(
        "/books",
        data=_form(token, title="Dune", authors="Frank Herbert", location_id=str(loc.id)),
        follow_redirects=False,
    )
    assert response.status_code == 303
    book = db.query(Book).one()
    assert response.headers["location"] == f"/books/{book.id}"
    assert book.added_by_id == user.id
    detail = auth_client.get(f"/books/{book.id}")
    assert "Dune" in detail.text and "Study &gt; A &gt; 1" in detail.text
    # The shelf is remembered for the next book.
    assert f'<option value="{loc.id}" selected>' in auth_client.get("/books/new").text


def test_add_book_validation_error(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/books/new")
    response = auth_client.post("/books", data=_form(token, title="", isbn="nope"))
    assert response.status_code == 400
    assert "Title is required" in response.text
    assert "valid ISBN" in response.text


def test_duplicate_warns_then_allows(auth_client: TestClient, db: Session) -> None:
    _book(db, "1984", isbn13="9780141036144")
    token = get_csrf(auth_client, "/books/new")
    first = auth_client.post("/books", data=_form(token, title="1984", isbn="9780141036144"))
    assert first.status_code == 409
    assert "You already have 1 copy" in first.text
    assert db.query(Book).count() == 1
    second = auth_client.post(
        "/books",
        data=_form(token, title="1984", isbn="9780141036144", confirm_copy="1"),
        follow_redirects=False,
    )
    assert second.status_code == 303
    assert db.query(Book).count() == 2


def test_save_and_add_another(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/books/new")
    response = auth_client.post(
        "/books", data=_form(token, title="Emma", next="add-another"), follow_redirects=False
    )
    assert response.headers["location"] == "/books/new"


def test_edit_and_delete(auth_client: TestClient, db: Session) -> None:
    book = _book(db, "Dnue")
    token = get_csrf(auth_client, f"/books/{book.id}/edit")
    auth_client.post(f"/books/{book.id}", data=_form(token, title="Dune", year="1965"))
    db.refresh(book)
    assert (book.title, book.year) == ("Dune", 1965)
    book_id = book.id
    auth_client.post(f"/books/{book_id}/delete", data=_form(token))
    db.expire_all()
    assert db.get(Book, book_id) is None


def test_missing_book_404(auth_client: TestClient) -> None:
    assert auth_client.get("/books/999").status_code == 404


def test_library_full_page_and_htmx_partial(auth_client: TestClient, db: Session) -> None:
    _book(db, "Dune", authors="Frank Herbert")
    _book(db, "Emma")
    full = auth_client.get("/library?q=dune")
    assert "<html" in full.text and "Dune" in full.text and "Emma" not in full.text
    partial = auth_client.get(
        "/library?q=emma", headers={"HX-Request": "true", "HX-Target": "results"}
    )
    assert "<html" not in partial.text
    assert "Emma" in partial.text and "Dune" not in partial.text
    assert "Vary" in partial.headers


def test_library_escapes_titles(auth_client: TestClient, db: Session) -> None:
    _book(db, "<script>alert(1)</script>")
    page = auth_client.get("/library")
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;" in page.text


# --- Regression tests for code-review fixes ------------------------------------------------


@pytest.mark.parametrize("value", ["²", "99999999999999999999", "-1", "1.5", " 1"])
def test_odd_filter_ids_are_ignored_not_500(
    auth_client: TestClient, db: Session, value: str
) -> None:
    _book(db, "Dune")
    for param in ("genre", "location"):
        response = auth_client.get(f"/library?{param}={value}")
        assert response.status_code == 200, (param, value)


def test_odd_year_is_a_field_error(db: Session) -> None:
    with pytest.raises(books.BookValidationError) as exc:
        books.parse_book_form(db, {"title": "Dune", "year": "²"})
    assert "year" in exc.value.errors


def test_parse_id() -> None:
    assert books.parse_id("42") == 42
    assert books.parse_id("") is None
    assert books.parse_id("²") is None
    assert books.parse_id("1" * 30) is None


def test_duplicate_warning_asks_to_reselect_photo(auth_client: TestClient, db: Session) -> None:
    from tests.conftest import make_image

    _book(db, "1984", isbn13="9780141036144")
    token = get_csrf(auth_client, "/books/new")
    response = auth_client.post(
        "/books",
        data={"title": "1984", "isbn": "9780141036144", "csrf_token": token},
        files={"cover_file": ("c.png", make_image(fmt="PNG"), "image/png")},
    )
    assert response.status_code == 409
    assert "cover_file-error" in response.text
