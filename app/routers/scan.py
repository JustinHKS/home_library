"""Scan page: barcode/typed ISBN → lookup → one-tap confirm card → save → next book.

The camera runs in the browser (static/js/scan.js). It submits the decoded ISBN to
/scan/lookup exactly like the typed-ISBN form, so both paths share one server flow.
"""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Form, Request, status
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select

from app.auth import CurrentUser
from app.models import Book, Location, User, utcnow
from app.routers.books import FORM_FIELDS, form_from_lookup
from app.routers.deps import (
    PROTECTED,
    Db,
    HttpClient,
    remember_location,
    remembered_location,
    schedule_cover_download,
)
from app.services import books as book_svc
from app.services import genres as genre_svc
from app.services import locations as location_svc
from app.services.genre_suggest import rank_genres
from app.services.isbn import to_isbn13
from app.services.lookup import lookup_isbn, search_titles
from app.templating import templates

router = APIRouter(prefix="/scan", dependencies=PROTECTED)

RECENT_LIMIT = 8
MAX_GENRE_CHIPS = 3


def _recent(db: Db, user: User) -> list[Book]:
    """Books this user added in the last 12 hours, newest first."""
    since = utcnow() - timedelta(hours=12)
    query = (
        select(Book)
        .where(Book.added_by_id == user.id, Book.added_at >= since)
        .order_by(Book.added_at.desc(), Book.id.desc())
        .limit(RECENT_LIMIT)
    )
    return list(db.scalars(query))


@router.get("", response_class=HTMLResponse)
def scan_page(request: Request, db: Db, user: CurrentUser) -> HTMLResponse:
    context = {
        "active": "scan",
        "locations": location_svc.list_locations(db),
        "current": remembered_location(request, db),
        "recent": _recent(db, user),
    }
    return templates.TemplateResponse(request, "scan.html", context)


@router.post("/shelf")
def set_shelf(request: Request, db: Db, location_id: Annotated[str, Form()] = "") -> Response:
    location_pk = book_svc.parse_id(location_id)
    location = db.get(Location, location_pk) if location_pk is not None else None
    remember_location(request, location.id if location else None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _card(request: Request, context: dict[str, object], status_code: int = 200) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/scan_card.html", context, status_code=status_code
    )


@router.post("/lookup", response_class=HTMLResponse)
async def lookup(
    request: Request, db: Db, http: HttpClient, isbn: Annotated[str, Form()] = ""
) -> HTMLResponse:
    isbn13 = to_isbn13(isbn)
    if isbn13 is None:
        return _card(request, {"state": "invalid", "raw": isbn.strip()[:40]})

    current = remembered_location(request, db)
    copies = book_svc.find_copies(db, isbn13)
    found = await lookup_isbn(http, isbn13, request.app.state.settings.google_books_api_key)
    if found is None:
        return _card(request, {"state": "missing", "isbn13": isbn13, "copies": copies})

    all_genres = genre_svc.list_genres(db)
    ranked = [s.genre for s in rank_genres(found.subjects, all_genres)][:MAX_GENRE_CHIPS]
    form = form_from_lookup(db, found)
    form["location_id"] = str(current.id) if current else ""
    context = {
        "state": "found",
        "found": found,
        "form": form,
        "chips": ranked,
        "genres": all_genres,
        "current": current,
        "copies": copies,
    }
    return _card(request, context)


@router.post("/search", response_class=HTMLResponse)
async def search(
    request: Request, http: HttpClient, q: Annotated[str, Form()] = ""
) -> HTMLResponse:
    """Find a book by title/author when its barcode can't be scanned."""
    q = " ".join(q.split())[:200]
    results = await search_titles(http, q) if len(q) >= 2 else []
    return templates.TemplateResponse(
        request, "partials/scan_search.html", {"q": q, "results": results}
    )


@router.post("/save", response_class=HTMLResponse)
async def save(
    request: Request, db: Db, user: CurrentUser, background: BackgroundTasks
) -> HTMLResponse:
    raw = await request.form()
    form = {name: str(raw.get(name, "")) for name in FORM_FIELDS}
    # A genre picked from "Other genre…" wins over the suggestion chips.
    if other := str(raw.get("genre_other", "")):
        form["genre_id"] = other
    try:
        data = book_svc.parse_book_form(db, form)
    except book_svc.BookValidationError as exc:
        return _card(request, {"state": "error", "message": str(exc)}, status_code=400)

    book = book_svc.create_book(db, data, user)
    # Don't remember book.location_id here: it comes from the card, which may predate a shelf
    # change made with the "Adding to" selector, and would undo that change.
    schedule_cover_download(background, request, book)
    response = _card(request, {"state": "saved", "book": book, "recent": _recent(db, user)})
    # scan.js listens for this to resume scanning.
    response.headers["HX-Trigger"] = "scan:saved"
    return response
