import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.services import genres
from app.services.lookup import (
    GOOGLE_BOOKS_URL,
    OPEN_LIBRARY_SEARCH_URL,
    OPEN_LIBRARY_URL,
    lookup_isbn,
    make_client,
    parse_google_books,
    parse_open_library,
)

FIXTURES = Path(__file__).parent / "fixtures"
ORWELL = "9780141036144"
DUNE = "9780441172719"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text())


# --- Parsing ---------------------------------------------------------------------------------


def test_parse_open_library() -> None:
    book = parse_open_library(ORWELL, fixture(f"openlibrary_{ORWELL}"))
    assert book is not None
    assert book.title == "Nineteen eighty-four"
    assert book.authors == ["George Orwell"]
    assert book.publisher == "Penguin Books"
    assert book.year == 1989
    assert book.cover_url == "https://covers.openlibrary.org/b/id/14368437-L.jpg"
    assert "Dystopias" in book.subjects
    assert len(book.subjects) <= 60
    assert book.source == "Open Library"


def test_parse_open_library_empty() -> None:
    assert parse_open_library(ORWELL, {}) is None


def test_parse_google_books() -> None:
    book = parse_google_books(ORWELL, fixture(f"googlebooks_{ORWELL}"))
    assert book is not None
    assert book.title == "Nineteen Eighty-Four: A Novel"
    assert book.year == 2008
    assert book.cover_url is not None
    assert book.cover_url.startswith("https://") and "edge=curl" not in book.cover_url
    assert book.subjects == ["Fiction", "Dystopian", "Classics"]
    assert book.description.startswith("'Who controls the past")
    assert "<" not in book.description


def test_parse_google_books_rejects_other_isbn() -> None:
    assert parse_google_books(DUNE, fixture(f"googlebooks_{ORWELL}")) is None
    assert parse_google_books(ORWELL, {"totalItems": 0}) is None


# --- Fallback behaviour -------------------------------------------------------------------------


async def _lookup(isbn: str) -> Any:
    async with make_client() as client:
        return await lookup_isbn(client, isbn, google_api_key="test-key")


@respx.mock
async def test_open_library_hit_skips_google() -> None:
    respx.get(OPEN_LIBRARY_URL).respond(json=fixture(f"openlibrary_{ORWELL}"))
    google = respx.get(GOOGLE_BOOKS_URL)
    book = await _lookup(ORWELL)
    assert book.source == "Open Library"
    assert not google.called


@respx.mock
async def test_falls_back_to_google_when_open_library_has_nothing() -> None:
    respx.get(OPEN_LIBRARY_URL).respond(json={})
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(json={"docs": []})
    google = respx.get(GOOGLE_BOOKS_URL).respond(json=fixture(f"googlebooks_{ORWELL}"))
    book = await _lookup(ORWELL)
    assert book.source == "Google Books"
    assert google.calls.last.request.url.params["key"] == "test-key"


@respx.mock
@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(500),
        httpx.Response(429),
        httpx.ConnectTimeout("slow"),
        httpx.Response(200, text="<html>"),
    ],
)
async def test_open_library_failure_falls_back(failure: Any) -> None:
    route = respx.get(OPEN_LIBRARY_URL)
    if isinstance(failure, Exception):
        route.mock(side_effect=failure)
    else:
        route.mock(return_value=failure)
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(json={"docs": []})
    respx.get(GOOGLE_BOOKS_URL).respond(json=fixture(f"googlebooks_{ORWELL}"))
    assert (await _lookup(ORWELL)).source == "Google Books"


@respx.mock
async def test_both_fail_returns_none() -> None:
    respx.get(OPEN_LIBRARY_URL).respond(json={})
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(json={"docs": []})
    respx.get(GOOGLE_BOOKS_URL).respond(status_code=429)
    assert await _lookup(ORWELL) is None


# --- Add page lookup ------------------------------------------------------------------------------


@respx.mock
def test_add_page_lookup_prefills_with_suggested_genre(
    auth_client: TestClient, db: Session
) -> None:
    genres.seed_default_genres(db)
    respx.get(OPEN_LIBRARY_URL).respond(json=fixture(f"openlibrary_{DUNE}"))
    page = auth_client.get("/books/new?lookup=1&isbn=0-441-17271-7")
    assert "Found on Open Library" in page.text
    assert 'value="Dune"' in page.text
    assert 'value="Frank Herbert"' in page.text
    sci_fi = next(g for g in genres.list_genres(db) if g.name == "Science Fiction")
    assert f'<option value="{sci_fi.id}" selected>' in page.text
    assert "covers.openlibrary.org" in page.text  # carried in a hidden field


@respx.mock
def test_add_page_lookup_not_found(auth_client: TestClient) -> None:
    respx.get(OPEN_LIBRARY_URL).respond(json={})
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(json={"docs": []})
    respx.get(GOOGLE_BOOKS_URL).respond(json={"totalItems": 0})
    page = auth_client.get(f"/books/new?lookup=1&isbn={ORWELL}")
    assert "No details found" in page.text
    assert f'value="{ORWELL}"' in page.text


def test_add_page_lookup_invalid_isbn(auth_client: TestClient) -> None:
    page = auth_client.get("/books/new?lookup=1&isbn=12345")
    assert "isn&#39;t a valid ISBN" in page.text


SEARCH_DOC = {
    "key": "/works/OL37928033W",
    "title": "What's Keeping You Broke?",
    "author_name": ["T. The Simple Sum"],
    "first_publish_year": 2024,
    "publisher": ["Wiley"],
    "number_of_pages_median": 288,
    "isbn": ["9781394268580", "1394268580"],
    "cover_i": 14845544,
    "subject": ["Personal finance"],
}


@respx.mock
async def test_open_library_timeout_is_retried() -> None:
    route = respx.get(OPEN_LIBRARY_URL).mock(
        side_effect=[
            httpx.ReadTimeout("slow"),
            httpx.Response(200, json=fixture(f"openlibrary_{ORWELL}")),
        ]
    )
    book = await _lookup(ORWELL)
    assert book.source == "Open Library" and route.call_count == 2


@respx.mock
async def test_falls_back_to_open_library_search() -> None:
    respx.get(OPEN_LIBRARY_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(json={"docs": [SEARCH_DOC]})
    google = respx.get(GOOGLE_BOOKS_URL)
    book = await _lookup("9781394268580")
    assert book.title == "What's Keeping You Broke?" and book.pages == 288
    assert book.cover_url == "https://covers.openlibrary.org/b/id/14845544-L.jpg"
    assert not google.called


@respx.mock
async def test_search_titles() -> None:
    from app.services.lookup import search_titles

    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(json={"docs": [SEARCH_DOC, {"title": ""}]})
    async with make_client() as client:
        results = await search_titles(client, "keeping you broke")
    assert [r.isbn13 for r in results] == ["9781394268580"]
