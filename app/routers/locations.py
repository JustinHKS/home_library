"""Manage physical locations (room > bookcase > shelf)."""

from itertools import groupby
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.errors import UserError
from app.models import Location
from app.routers.deps import PROTECTED, Db
from app.services import locations as svc
from app.templating import flash, templates

router = APIRouter(prefix="/locations", dependencies=PROTECTED)


def _get(db: Db, location_id: int) -> Location:
    location = db.get(Location, location_id)
    if location is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Location not found")
    return location


def _list_page(request: Request, db: Db, status_code: int = 200, **extra: object) -> HTMLResponse:
    locations = svc.list_locations(db)
    rooms = [(room, list(locs)) for room, locs in groupby(locations, key=lambda loc: loc.room)]
    context = {"active": "locations", "rooms": rooms, "counts": svc.book_counts(db), **extra}
    return templates.TemplateResponse(request, "locations.html", context, status_code=status_code)


@router.get("", response_class=HTMLResponse)
def list_page(request: Request, db: Db) -> HTMLResponse:
    return _list_page(request, db)


@router.post("", response_model=None)
def create(
    request: Request,
    db: Db,
    room: Annotated[str, Form()],
    bookcase: Annotated[str, Form()] = "",
    shelf: Annotated[str, Form()] = "",
    shelf_count: Annotated[int | None, Form()] = None,
) -> Response:
    try:
        if shelf_count and not shelf.strip():
            created = svc.create_bookcase_shelves(db, room, bookcase, shelf_count)
            flash(request, f"Added {len(created)} shelves." if created else "Those shelves exist.")
        else:
            location = svc.create_location(db, room, bookcase, shelf)
            flash(request, f"Added {location.label}.")
    except UserError as exc:
        form = {"room": room, "bookcase": bookcase, "shelf": shelf, "shelf_count": shelf_count}
        return _list_page(request, db, status.HTTP_400_BAD_REQUEST, error=str(exc), form=form)
    return RedirectResponse("/locations", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/{location_id}/edit", response_class=HTMLResponse)
def edit_form(request: Request, db: Db, location_id: int) -> HTMLResponse:
    location = _get(db, location_id)
    return templates.TemplateResponse(
        request, "location_edit.html", {"active": "locations", "location": location}
    )


@router.post("/{location_id}", response_model=None)
def update(
    request: Request,
    db: Db,
    location_id: int,
    room: Annotated[str, Form()],
    bookcase: Annotated[str, Form()] = "",
    shelf: Annotated[str, Form()] = "",
) -> Response:
    location = _get(db, location_id)
    try:
        svc.update_location(db, location, room, bookcase, shelf)
    except UserError as exc:
        db.rollback()
        context = {"active": "locations", "location": location, "error": str(exc)}
        return templates.TemplateResponse(
            request, "location_edit.html", context, status_code=status.HTTP_400_BAD_REQUEST
        )
    flash(request, f"Saved {location.label}.")
    return RedirectResponse("/locations", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{location_id}/delete")
def delete(request: Request, db: Db, location_id: int) -> RedirectResponse:
    location = _get(db, location_id)
    label = location.label
    svc.delete_location(db, location)
    flash(request, f"Deleted {label}. Its books are kept, without a location.")
    return RedirectResponse("/locations", status_code=status.HTTP_303_SEE_OTHER)
