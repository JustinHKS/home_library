import json
import re
from pathlib import Path

import respx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Book, User
from app.services import genres, locations
from app.services.lookup import GOOGLE_BOOKS_URL, OPEN_LIBRARY_SEARCH_URL, OPEN_LIBRARY_URL
from tests.conftest import get_csrf, make_image

FIXTURES = Path(__file__).parent / "fixtures"
DUNE = "9780441172719"


def _mock_cover_host() -> respx.Route:
    return respx.get(url__regex=r"https://covers\.openlibrary\.org/.*").respond(
        content=make_image(), headers={"content-type": "image/jpeg"}
    )


def _ol(isbn: str) -> dict[str, object]:
    data: dict[str, object] = json.loads((FIXTURES / f"openlibrary_{isbn}.json").read_text())
    return data


def _hx(token: str) -> dict[str, str]:
    return {"HX-Request": "true", "X-CSRF-Token": token}


def _hidden_fields(html: str) -> dict[str, str]:
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html))
    # Jinja escapes attribute values; undo the common ones for re-posting.
    return {
        k: v.replace("&#39;", "'").replace("&amp;", "&").replace("&#34;", '"')
        for k, v in fields.items()
    }


def test_scan_page(auth_client: TestClient, db: Session) -> None:
    loc = locations.create_location(db, "Study", "A", "1")
    page = auth_client.get("/scan")
    assert page.status_code == 200
    assert "Start camera" in page.text
    assert "zxing-browser.min.js" in page.text
    assert f'<option value="{loc.id}"' in page.text


def test_set_shelf_is_remembered(auth_client: TestClient, db: Session) -> None:
    loc = locations.create_location(db, "Study", "A", "1")
    token = get_csrf(auth_client, "/scan")
    response = auth_client.post(
        "/scan/shelf", data={"location_id": str(loc.id)}, headers=_hx(token)
    )
    assert response.status_code == 204
    assert f'<option value="{loc.id}" selected>' in auth_client.get("/scan").text
    auth_client.post("/scan/shelf", data={"location_id": ""}, headers=_hx(token))
    assert (
        "selected>"
        not in auth_client.get("/scan").text.split('id="shelf"')[1].split("</select>")[0]
    )


def test_set_shelf_requires_csrf(auth_client: TestClient) -> None:
    assert auth_client.post("/scan/shelf", data={"location_id": "1"}).status_code == 403


@respx.mock
def test_lookup_shows_confirm_card_then_save(
    auth_client: TestClient, db: Session, user: User
) -> None:
    genres.seed_default_genres(db)
    loc = locations.create_location(db, "Study", "A", "1")
    token = get_csrf(auth_client, "/scan")
    auth_client.post("/scan/shelf", data={"location_id": str(loc.id)}, headers=_hx(token))
    respx.get(OPEN_LIBRARY_URL).respond(json=_ol(DUNE))
    cover_route = _mock_cover_host()

    card = auth_client.post("/scan/lookup", data={"isbn": DUNE}, headers=_hx(token))
    assert card.status_code == 200
    assert "<html" not in card.text
    assert "Dune" in card.text and "Frank Herbert" in card.text
    assert "Study &gt; A &gt; 1" in card.text
    # The best-ranked genre chip is preselected.
    checked = re.search(r'name="genre_id" value="(\d+)" checked><span>([^<]+)<', card.text)
    assert checked and checked.group(2) == "Science Fiction"

    fields = _hidden_fields(card.text)
    fields["genre_id"] = checked.group(1)
    saved = auth_client.post("/scan/save", data=fields, headers=_hx(token))
    assert saved.status_code == 200
    assert saved.headers["HX-Trigger"] == "scan:saved"
    assert "Added" in saved.text and 'hx-swap-oob="true"' in saved.text

    book = db.query(Book).one()
    assert (book.title, book.isbn13, book.location_id, book.added_by_id) == (
        "Dune",
        DUNE,
        loc.id,
        user.id,
    )
    assert book.genre is not None and book.genre.name == "Science Fiction"
    assert book.cover_url_source and "covers.openlibrary.org" in book.cover_url_source
    assert "Science fiction" in book.subjects
    # The cover was downloaded in a background task after the response.
    assert cover_route.called
    db.refresh(book)
    assert book.cover_path == f"{book.id}.jpg"
    assert auth_client.get(f"/covers/{book.id}.jpg").headers["content-type"] == "image/jpeg"


@respx.mock
def test_other_genre_overrides_chip(auth_client: TestClient, db: Session) -> None:
    genres.seed_default_genres(db)
    poetry = next(g for g in genres.list_genres(db) if g.name == "Poetry")
    token = get_csrf(auth_client, "/scan")
    respx.get(OPEN_LIBRARY_URL).respond(json=_ol(DUNE))
    _mock_cover_host()
    fields = _hidden_fields(
        auth_client.post("/scan/lookup", data={"isbn": DUNE}, headers=_hx(token)).text
    )
    fields.update(genre_id="", genre_other=str(poetry.id))
    auth_client.post("/scan/save", data=fields, headers=_hx(token))
    assert db.query(Book).one().genre_id == poetry.id


@respx.mock
def test_duplicate_warning_on_card(auth_client: TestClient, db: Session) -> None:
    db.add(Book(title="Dune", isbn13=DUNE))
    db.commit()
    token = get_csrf(auth_client, "/scan")
    respx.get(OPEN_LIBRARY_URL).respond(json=_ol(DUNE))
    _mock_cover_host()
    card = auth_client.post("/scan/lookup", data={"isbn": DUNE}, headers=_hx(token))
    assert "You already have 1 copy" in card.text and "1 with no location" in card.text
    fields = _hidden_fields(card.text)
    auth_client.post("/scan/save", data=fields, headers=_hx(token))
    assert db.query(Book).count() == 2  # warned, but still allowed


@respx.mock
def test_lookup_not_found(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/scan")
    respx.get(OPEN_LIBRARY_URL).respond(json={})
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(json={"docs": []})
    respx.get(GOOGLE_BOOKS_URL).respond(json={"totalItems": 0})
    card = auth_client.post("/scan/lookup", data={"isbn": DUNE}, headers=_hx(token))
    assert "No details found" in card.text
    assert f"/books/new?isbn={DUNE}" in card.text


def test_lookup_invalid(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/scan")
    card = auth_client.post("/scan/lookup", data={"isbn": "12345"}, headers=_hx(token))
    assert "valid ISBN" in card.text and "12345" in card.text


def test_save_validation_error(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/scan")
    response = auth_client.post("/scan/save", data={"title": ""}, headers=_hx(token))
    assert response.status_code == 400
    assert "Title is required" in response.text


def test_scan_requires_login(client: TestClient) -> None:
    assert client.get("/scan", follow_redirects=False).status_code == 303


@respx.mock
def test_changing_shelf_mid_card_is_not_undone(auth_client: TestClient, db: Session) -> None:
    first = locations.create_location(db, "Study", "A", "1")
    second = locations.create_location(db, "Study", "A", "2")
    token = get_csrf(auth_client, "/scan")
    auth_client.post("/scan/shelf", data={"location_id": str(first.id)}, headers=_hx(token))
    respx.get(OPEN_LIBRARY_URL).respond(json=_ol(DUNE))
    _mock_cover_host()
    fields = _hidden_fields(
        auth_client.post("/scan/lookup", data={"isbn": DUNE}, headers=_hx(token)).text
    )
    # The user switches shelf while the card is open, then saves the card.
    auth_client.post("/scan/shelf", data={"location_id": str(second.id)}, headers=_hx(token))
    auth_client.post("/scan/save", data=fields, headers=_hx(token))
    assert f'<option value="{second.id}" selected>' in auth_client.get("/scan").text


@respx.mock
def test_title_search_lists_books(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/scan")
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(
        json={
            "docs": [
                {"title": "Dune", "author_name": ["Frank Herbert"], "isbn": [DUNE], "cover_i": 1},
                {"title": "Dune Messiah", "author_name": ["Frank Herbert"]},
            ]
        }
    )
    page = auth_client.post("/scan/search", data={"q": "dune herbert"}, headers=_hx(token))
    assert page.status_code == 200
    assert f'"isbn": "{DUNE}"' in page.text  # "Use" re-runs the normal ISBN lookup
    assert "/books/new?title=Dune%20Messiah" in page.text  # no ISBN: add by hand


@respx.mock
def test_title_search_no_results(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/scan")
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(json={"docs": []})
    page = auth_client.post("/scan/search", data={"q": "zzzz"}, headers=_hx(token))
    assert "No matches" in page.text
