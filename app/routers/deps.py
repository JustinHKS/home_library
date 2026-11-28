"""Shared router dependencies."""

from typing import Annotated

import httpx
from fastapi import BackgroundTasks, Depends, Request
from sqlalchemy.orm import Session

from app.auth import require_user, verify_csrf
from app.db import get_db
from app.models import Book, Location
from app.services.covers import cache_cover

Db = Annotated[Session, Depends(get_db)]

# Every logged-in router uses this: requires a user and checks CSRF on POST.
PROTECTED = [Depends(require_user), Depends(verify_csrf)]


# --- "Current shelf" ------------------------------------------------------------------------
# The last location used (manual add or scan) is remembered per session, so adding a whole
# shelf of books doesn't mean picking the shelf every time.

_LOCATION_KEY = "current_location_id"


def remember_location(request: Request, location_id: int | None) -> None:
    if location_id is None:
        request.session.pop(_LOCATION_KEY, None)
    else:
        request.session[_LOCATION_KEY] = location_id


def remembered_location(request: Request, db: Session) -> Location | None:
    location_id = request.session.get(_LOCATION_KEY)
    return db.get(Location, location_id) if isinstance(location_id, int) else None


def http_client(request: Request) -> httpx.AsyncClient:
    client: httpx.AsyncClient = request.app.state.http
    return client


HttpClient = Annotated[httpx.AsyncClient, Depends(http_client)]


def schedule_cover_download(background: BackgroundTasks, request: Request, book: Book) -> None:
    """Queue a cover download for a just-saved book, if it has a cover URL and no image yet."""
    if book.cover_url_source and not book.cover_path:
        state = request.app.state
        background.add_task(
            cache_cover,
            state.sessionmaker,
            state.http,
            state.settings.data_dir,
            book.id,
            book.cover_url_source,
        )
