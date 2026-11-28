"""Shared router dependencies."""

from typing import Annotated

import httpx
from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.auth import require_user, verify_csrf
from app.db import get_db
from app.models import Location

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
