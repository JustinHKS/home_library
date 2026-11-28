"""Manage the genre list."""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.errors import UserError
from app.models import Genre
from app.routers.deps import PROTECTED, Db
from app.services import genres as svc
from app.templating import flash, templates

router = APIRouter(prefix="/genres", dependencies=PROTECTED)


def _get(db: Db, genre_id: int) -> Genre:
    genre = db.get(Genre, genre_id)
    if genre is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Genre not found")
    return genre


def _list_page(request: Request, db: Db, status_code: int = 200, **extra: object) -> HTMLResponse:
    context = {
        "active": "genres",
        "genres": svc.list_genres(db),
        "counts": svc.book_counts(db),
        **extra,
    }
    return templates.TemplateResponse(request, "genres.html", context, status_code=status_code)


@router.get("", response_class=HTMLResponse)
def list_page(request: Request, db: Db) -> HTMLResponse:
    return _list_page(request, db)


@router.post("", response_model=None)
def create(
    request: Request,
    db: Db,
    name: Annotated[str, Form()],
    keywords: Annotated[str, Form()] = "",
) -> Response:
    try:
        genre = svc.create_genre(db, name, keywords)
    except UserError as exc:
        form = {"name": name, "keywords": keywords}
        return _list_page(request, db, status.HTTP_400_BAD_REQUEST, error=str(exc), form=form)
    flash(request, f"Added {genre.name}.")
    return RedirectResponse("/genres", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/seed")
def seed(request: Request, db: Db) -> RedirectResponse:
    added = svc.seed_default_genres(db)
    flash(request, f"Added {added} starter genres." if added else "All starter genres exist.")
    return RedirectResponse("/genres", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/{genre_id}/edit", response_class=HTMLResponse)
def edit_form(request: Request, db: Db, genre_id: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "genre_edit.html", {"active": "genres", "genre": _get(db, genre_id)}
    )


@router.post("/{genre_id}", response_model=None)
def update(
    request: Request,
    db: Db,
    genre_id: int,
    name: Annotated[str, Form()],
    keywords: Annotated[str, Form()] = "",
    sort_order: Annotated[int, Form()] = 0,
) -> Response:
    genre = _get(db, genre_id)
    try:
        svc.update_genre(db, genre, name, keywords, sort_order)
    except UserError as exc:
        db.rollback()
        context = {"active": "genres", "genre": genre, "error": str(exc)}
        return templates.TemplateResponse(
            request, "genre_edit.html", context, status_code=status.HTTP_400_BAD_REQUEST
        )
    flash(request, f"Saved {genre.name}.")
    return RedirectResponse("/genres", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{genre_id}/delete")
def delete(request: Request, db: Db, genre_id: int) -> RedirectResponse:
    genre = _get(db, genre_id)
    name = genre.name
    svc.delete_genre(db, genre)
    flash(request, f"Deleted {name}. Its books are kept, without a genre.")
    return RedirectResponse("/genres", status_code=status.HTTP_303_SEE_OTHER)
