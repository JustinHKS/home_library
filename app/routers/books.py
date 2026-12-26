"""Library browsing, book detail, and manual add/edit/delete."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from starlette.datastructures import FormData, UploadFile

from app.auth import CurrentUser
from app.models import Book
from app.routers.deps import (
    PROTECTED,
    Db,
    HttpClient,
    remember_location,
    remembered_location,
    schedule_cover_download,
)
from app.services import books as svc
from app.services import covers, ebooks, reading
from app.services import genres as genre_svc
from app.services import locations as location_svc
from app.services.genre_suggest import suggest_genre
from app.services.isbn import to_isbn13
from app.services.lookup import BookLookup, lookup_isbn
from app.templating import flash, templates

router = APIRouter(dependencies=PROTECTED)

FORM_FIELDS = (
    "title", "authors", "isbn", "publisher", "year", "genre_id", "location_id", "notes",
    "cover_url", "subjects", "description", "pages",
)  # fmt: skip


def _get(db: Db, book_id: int) -> Book:
    book = svc.get_book(db, book_id)
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Book not found")
    return book


def _choices(db: Db) -> dict[str, object]:
    return {
        "genres": genre_svc.list_genres(db),
        "locations": location_svc.list_locations(db),
    }


# --- Library ---------------------------------------------------------------------------------


@router.get("/library", response_class=HTMLResponse)
def library(
    request: Request,
    db: Db,
    q: Annotated[str, Query(max_length=200)] = "",
    genre: str = "",
    location: str = "",
    format: str = "",
    sort: str = "recent",
    page: Annotated[int, Query(ge=1)] = 1,
) -> HTMLResponse:
    filters = svc.Filters(
        q=q.strip(), genre=genre, location=location, format=format, sort=sort, page=page
    )
    results = svc.search(db, filters)
    context = {
        "active": "library",
        "results": results,
        "filters": filters,
        "total_books": svc.count_books(db),
        **_choices(db),
    }
    # htmx live search swaps only the results list; a normal request gets the whole page.
    template = (
        "partials/book_results.html"
        if request.headers.get("HX-Target") == "results"
        else "library.html"
    )
    response = templates.TemplateResponse(request, template, context)
    response.headers["Vary"] = "HX-Request, HX-Target"
    return response


# --- Covers ---------------------------------------------------------------------------------


@router.get("/covers/{book_id}.jpg")
def cover_image(request: Request, book_id: int) -> FileResponse:
    path = covers.cover_file(request.app.state.settings.data_dir, book_id)
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No cover")
    # The URL carries ?v=<updated_at>, so a changed cover gets a new URL: cache "forever".
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


async def _read_upload(raw: FormData) -> bytes | None:
    upload = raw.get("cover_file")
    # request.form() yields Starlette's UploadFile (FastAPI's is a subclass of it).
    if not isinstance(upload, UploadFile) or not upload.filename:
        return None
    return await upload.read(covers.MAX_UPLOAD_BYTES + 1)


def _reselect_upload(raw: FormData, errors: dict[str, str] | None = None) -> dict[str, str]:
    """A re-rendered form can't keep a chosen file, so ask for it again instead of dropping
    the photo without a word."""
    errors = dict(errors or {})
    upload = raw.get("cover_file")
    if isinstance(upload, UploadFile) and upload.filename:
        errors["cover_file"] = "Choose the cover photo again before saving."
    return errors


def _apply_upload(request: Request, db: Db, book: Book, data: bytes | None) -> None:
    if data is None:
        return
    try:
        covers.store_upload(db, request.app.state.settings.data_dir, book, data)
    except covers.CoverError as exc:
        flash(request, f"The book was saved, but the cover photo couldn't be used: {exc}", "error")


# --- Add ------------------------------------------------------------------------------------


def _form_page(
    request: Request, db: Db, form: dict[str, str], *, book: Book | None = None,
    errors: dict[str, str] | None = None, copies: list[Book] | None = None, status_code: int = 200,
    lookup_status: tuple[str, str] | None = None,
) -> HTMLResponse:  # fmt: skip
    context = {
        "lookup_status": lookup_status,
        "active": "edit" if book else "add",
        "form": form,
        "book": book,
        "errors": errors or {},
        "copies": copies or [],
        **_choices(db),
    }
    return templates.TemplateResponse(request, "book_form.html", context, status_code=status_code)


def form_from_lookup(db: Db, found: BookLookup) -> dict[str, str]:
    """Pre-fill the book form from a lookup result, with a genre suggested from the subjects."""
    genre = suggest_genre(found.subjects, genre_svc.list_genres(db))
    return {
        "isbn": found.isbn13,
        "title": found.title,
        "authors": ", ".join(found.authors),
        "publisher": found.publisher or "",
        "year": str(found.year or ""),
        "genre_id": str(genre.id) if genre else "",
        "cover_url": found.cover_url or "",
        "subjects": ", ".join(found.subjects),
        "description": found.description,
        "pages": str(found.pages or ""),
    }


@router.get("/books/new", response_class=HTMLResponse)
async def new_form(
    request: Request,
    db: Db,
    http: HttpClient,
    isbn: str = "",
    title: str = "",
    lookup: bool = False,
) -> HTMLResponse:
    location = remembered_location(request, db)
    form = {"isbn": isbn, "title": title}
    lookup_status = None
    if lookup and isbn:
        isbn13 = to_isbn13(isbn)
        if isbn13 is None:
            lookup_status = ("error", "That isn't a valid ISBN. Check the digits and try again.")
        elif found := await lookup_isbn(
            http, isbn13, request.app.state.settings.google_books_api_key
        ):
            form = form_from_lookup(db, found)
            lookup_status = ("found", f"Found on {found.source}. Check the details and save.")
        else:
            form["isbn"] = isbn13
            lookup_status = ("missing", "No details found for that ISBN. Fill them in below.")
    form["location_id"] = str(location.id) if location else ""
    return _form_page(request, db, form, lookup_status=lookup_status)


@router.post("/books", response_model=None)
async def create(
    request: Request, db: Db, user: CurrentUser, background: BackgroundTasks
) -> Response:
    raw = await request.form()
    form = {name: str(raw.get(name, "")) for name in FORM_FIELDS}
    try:
        data = svc.parse_book_form(db, form)
    except svc.BookValidationError as exc:
        errors = _reselect_upload(raw, exc.errors)
        return _form_page(request, db, form, errors=errors, status_code=400)

    copies = svc.find_copies(db, data.isbn13)
    if copies and raw.get("confirm_copy") != "1":
        # Warn, but let the user add another copy with one more tap.
        errors = _reselect_upload(raw)
        return _form_page(request, db, form, copies=copies, errors=errors, status_code=409)

    upload = await _read_upload(raw)
    book = svc.create_book(db, data, user)
    remember_location(request, book.location_id)
    flash(request, f"Added “{book.title}”.")
    _apply_upload(request, db, book, upload)
    schedule_cover_download(background, request, book)
    if raw.get("next") == "add-another":
        return RedirectResponse("/books/new", status_code=status.HTTP_303_SEE_OTHER)
    return RedirectResponse(f"/books/{book.id}", status_code=status.HTTP_303_SEE_OTHER)


# --- Detail / edit / delete -----------------------------------------------------------------


@router.get("/books/{book_id}", response_class=HTMLResponse)
def detail(request: Request, db: Db, user: CurrentUser, book_id: int) -> HTMLResponse:
    book = _get(db, book_id)
    copies = svc.find_copies(db, book.isbn13, exclude_id=book.id)
    context = {
        "active": "library",
        "book": book,
        "copies": copies,
        "reading": reading.find_reading(db, user, book),
        "opinions": reading.opinions(db, book),
        "dropbox_enabled": request.app.state.settings.dropbox_enabled,
    }
    return templates.TemplateResponse(request, "book_detail.html", context)


@router.get("/books/{book_id}/edit", response_class=HTMLResponse)
def edit_form(request: Request, db: Db, book_id: int) -> HTMLResponse:
    book = _get(db, book_id)
    form = {
        "title": book.title,
        "authors": book.authors,
        "isbn": book.isbn13 or "",
        "publisher": book.publisher or "",
        "year": str(book.year or ""),
        "genre_id": str(book.genre_id or ""),
        "location_id": str(book.location_id or ""),
        "notes": book.notes,
    }
    return _form_page(request, db, form, book=book)


@router.post("/books/{book_id}", response_model=None)
async def update(request: Request, db: Db, book_id: int) -> Response:
    book = _get(db, book_id)
    raw = await request.form()
    form = {name: str(raw.get(name, "")) for name in FORM_FIELDS}
    try:
        data = svc.parse_book_form(db, form)
    except svc.BookValidationError as exc:
        errors = _reselect_upload(raw, exc.errors)
        return _form_page(request, db, form, book=book, errors=errors, status_code=400)
    if book.is_ebook:
        data.location_id = None  # ebooks don't live on a shelf
    upload = await _read_upload(raw)
    svc.update_book(db, book, data)
    flash(request, "Saved.")
    if raw.get("remove_cover") == "1":
        covers.remove_cover(db, request.app.state.settings.data_dir, book)
    _apply_upload(request, db, book, upload)
    return RedirectResponse(f"/books/{book.id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/books/{book_id}/delete")
def delete(request: Request, db: Db, user: CurrentUser, book_id: int) -> RedirectResponse:
    book = _get(db, book_id)
    if book.is_ebook and not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can delete ebooks")
    title, book_id, was_ebook, ext = book.title, book.id, book.is_ebook, book.ebook_extension
    svc.delete_book(db, book)
    data_dir = request.app.state.settings.data_dir
    covers.delete_cover(data_dir, book_id)
    if was_ebook:
        ebooks.delete_ebook_file(data_dir, book_id, ext)
    flash(request, f"Deleted “{title}”.")
    return RedirectResponse("/library", status_code=status.HTTP_303_SEE_OTHER)
