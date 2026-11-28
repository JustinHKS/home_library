"""ISBN lookup: Open Library first, Google Books as the fallback.

Both APIs are mapped to one `BookLookup`. Network problems, rate limits (HTTP 429) and odd
responses are logged and treated as "not found" for that source, so a lookup never crashes
the scan page; the user can always fill the form in by hand.
"""

import html
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import httpx

logger = logging.getLogger(__name__)

OPEN_LIBRARY_URL = "https://openlibrary.org/api/books"
OPEN_LIBRARY_SEARCH_URL = "https://openlibrary.org/search.json"
SEARCH_FIELDS = (
    "key,title,subtitle,author_name,first_publish_year,publisher,number_of_pages_median,"
    "subject,cover_i,isbn,ratings_average,ratings_count,readinglog_count,language"
)
GOOGLE_BOOKS_URL = "https://www.googleapis.com/books/v1/volumes"
# Open Library asks API clients to identify themselves.
USER_AGENT = "HomeLibrary/0.1 (+https://github.com/JustinHKS/home_library)"
# Open Library is sometimes slow (several seconds) under load; give it room, retry once.
TIMEOUT = httpx.Timeout(12.0, connect=5.0)
MAX_SUBJECTS = 60

_YEAR = re.compile(r"\b(1[5-9]\d\d|20\d\d)\b")
_TAGS = re.compile(r"<[^>]+>")


@dataclass
class BookLookup:
    isbn13: str
    title: str
    source: str  # "Open Library" or "Google Books"
    authors: list[str] = field(default_factory=list)
    publisher: str | None = None
    year: int | None = None
    cover_url: str | None = None
    subjects: list[str] = field(default_factory=list)
    description: str = ""
    pages: int | None = None


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": USER_AGENT}
    )


def _year(text: str | None) -> int | None:
    match = _YEAR.search(text or "")
    return int(match.group(1)) if match else None


def _pages(value: Any) -> int | None:
    return value if isinstance(value, int) and 10 <= value <= 10_000 else None


def _dedupe(items: list[str], limit: int) -> list[str]:
    seen: dict[str, str] = {}
    for item in items:
        item = " ".join(item.split())
        if item and item.lower() not in seen:
            seen[item.lower()] = item
    return list(seen.values())[:limit]


def _strip_html(text: str) -> str:
    return " ".join(html.unescape(_TAGS.sub(" ", text)).split())


def parse_open_library(isbn13: str, payload: dict[str, Any]) -> BookLookup | None:
    data = payload.get(f"ISBN:{isbn13}")
    if not isinstance(data, dict) or not data.get("title"):
        return None
    title = data["title"]
    if data.get("subtitle"):
        title = f"{title}: {data['subtitle']}"
    cover = data.get("cover") or {}
    return BookLookup(
        isbn13=isbn13,
        title=title,
        source="Open Library",
        authors=_dedupe([a.get("name", "") for a in data.get("authors", [])], 10),
        publisher=next((p.get("name") for p in data.get("publishers", []) if p.get("name")), None),
        year=_year(data.get("publish_date")),
        cover_url=cover.get("large") or cover.get("medium"),
        subjects=_dedupe([s.get("name", "") for s in data.get("subjects", [])], MAX_SUBJECTS),
        pages=_pages(data.get("number_of_pages")),
    )


def parse_google_books(isbn13: str, payload: dict[str, Any]) -> BookLookup | None:
    for item in payload.get("items") or []:
        info = item.get("volumeInfo") or {}
        identifiers = {i.get("identifier") for i in info.get("industryIdentifiers", [])}
        # q=isbn: occasionally returns loose matches; only accept the exact book.
        if (
            identifiers
            and isbn13 not in identifiers
            and isbn13[3:12] not in {(i or "")[:9] for i in identifiers}
        ):
            continue
        if not info.get("title"):
            continue
        title = info["title"] + (f": {info['subtitle']}" if info.get("subtitle") else "")
        images = info.get("imageLinks") or {}
        cover = images.get("thumbnail") or images.get("smallThumbnail")
        if cover:
            cover = cover.replace("http://", "https://").replace("&edge=curl", "")
        # Categories look like "Fiction / Dystopian": split them into separate subjects.
        subjects = [part for c in info.get("categories", []) for part in c.split("/")]
        return BookLookup(
            isbn13=isbn13,
            title=title,
            source="Google Books",
            authors=_dedupe(info.get("authors", []), 10),
            publisher=info.get("publisher"),
            year=_year(info.get("publishedDate")),
            cover_url=cover,
            subjects=_dedupe(subjects, MAX_SUBJECTS),
            description=_strip_html(info.get("description") or "")[:5000],
            pages=_pages(info.get("pageCount")),
        )
    return None


async def _get_json(client: httpx.AsyncClient, url: str, params: dict[str, str]) -> Any:
    response = await client.get(url, params=params)
    response.raise_for_status()
    return response.json()


async def fetch_open_library(client: httpx.AsyncClient, isbn13: str) -> BookLookup | None:
    params = {"bibkeys": f"ISBN:{isbn13}", "format": "json", "jscmd": "data"}
    try:
        payload = await _get_json(client, OPEN_LIBRARY_URL, params)
    except (httpx.TimeoutException, httpx.RemoteProtocolError):
        payload = await _get_json(client, OPEN_LIBRARY_URL, params)  # one retry
    return parse_open_library(isbn13, payload) if isinstance(payload, dict) else None


def search_doc_to_lookup(doc: dict[str, Any], isbn13: str | None = None) -> BookLookup | None:
    """Map an Open Library search result to a BookLookup (used for ISBN and title search)."""
    if not doc.get("title"):
        return None
    if isbn13 is None:
        from app.services.isbn import to_isbn13

        isbn13 = next((i for i in (to_isbn13(x) for x in doc.get("isbn", [])) if i), None)
    title = doc["title"] + (f": {doc['subtitle']}" if doc.get("subtitle") else "")
    cover = (
        f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-L.jpg"
        if doc.get("cover_i")
        else None
    )
    return BookLookup(
        isbn13=isbn13 or "",
        title=title,
        source="Open Library",
        authors=_dedupe(doc.get("author_name", []), 10),
        publisher=next(iter(doc.get("publisher", [])), None),
        year=doc.get("first_publish_year")
        if isinstance(doc.get("first_publish_year"), int)
        else None,
        cover_url=cover,
        subjects=_dedupe(doc.get("subject", []), MAX_SUBJECTS),
        pages=_pages(doc.get("number_of_pages_median")),
    )


async def fetch_open_library_search(client: httpx.AsyncClient, isbn13: str) -> BookLookup | None:
    """Second Open Library route (the search index), used when the books API fails."""
    params = {"isbn": isbn13, "fields": SEARCH_FIELDS, "limit": "1"}
    payload = await _get_json(client, OPEN_LIBRARY_SEARCH_URL, params)
    docs = payload.get("docs") if isinstance(payload, dict) else None
    return search_doc_to_lookup(docs[0], isbn13) if docs else None


async def search_titles(client: httpx.AsyncClient, text: str, limit: int = 8) -> list[BookLookup]:
    """Find books by title/author (for covers whose barcode is hidden by a price tag)."""
    params = {"q": text, "fields": SEARCH_FIELDS, "limit": str(limit)}
    try:
        payload = await _get_json(client, OPEN_LIBRARY_SEARCH_URL, params)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Open Library title search failed: %r", exc)
        return []
    docs = payload.get("docs", []) if isinstance(payload, dict) else []
    return [r for r in (search_doc_to_lookup(d) for d in docs) if r is not None]


async def fetch_google_books(
    client: httpx.AsyncClient, isbn13: str, api_key: str | None = None
) -> BookLookup | None:
    params = {"q": f"isbn:{isbn13}", "maxResults": "3"}
    if api_key:
        params["key"] = api_key
    payload = await _get_json(client, GOOGLE_BOOKS_URL, params)
    return parse_google_books(isbn13, payload) if isinstance(payload, dict) else None


async def lookup_isbn(
    client: httpx.AsyncClient, isbn13: str, google_api_key: str | None = None
) -> BookLookup | None:
    """Look up a (validated) ISBN-13. Returns None when neither source knows the book."""
    sources: list[tuple[str, Callable[[], Awaitable[BookLookup | None]]]] = [
        ("Open Library", partial(fetch_open_library, client, isbn13)),
        ("Open Library search", partial(fetch_open_library_search, client, isbn13)),
        ("Google Books", partial(fetch_google_books, client, isbn13, google_api_key)),
    ]
    for name, fetch in sources:
        try:
            result = await fetch()
        except (httpx.HTTPError, ValueError) as exc:  # network, HTTP status, bad JSON
            logger.warning("%s lookup for %s failed: %r", name, isbn13, exc)  # repr shows the type
            continue
        if result is not None:
            return result
    return None
