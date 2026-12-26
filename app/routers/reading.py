"""A user's own reading notes: catch thoughts, recall each chapter, say how the book felt."""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.auth import CurrentUser
from app.errors import UserError
from app.models import Book, Reading, User
from app.routers.deps import PROTECTED, Db
from app.services import books as book_svc
from app.services import reading as svc
from app.templating import flash, templates

router = APIRouter(dependencies=PROTECTED)

Field = Annotated[str, Form()]


def _book(db: Db, book_id: int) -> Book:
    book = book_svc.get_book(db, book_id)
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Book not found")
    return book


def _reading(db: Db, user: User, reading_id: int) -> Reading:
    """The signed-in user's own notes. Someone else's are simply not found."""
    reading = svc.get_reading(db, user, reading_id)
    if reading is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notes not found")
    return reading


def _number(raw: str) -> int | None:
    """None if blank; 0 (always out of range, so rejected) if it isn't a number."""
    return (book_svc.parse_id(raw.strip()) or 0) if raw.strip() else None


def _go(reading: Reading, path: str = "") -> RedirectResponse:
    return RedirectResponse(f"/reading/{reading.id}{path}", status_code=status.HTTP_303_SEE_OTHER)


def _page(
    request: Request,
    name: str,
    tab: str,
    subject: Reading | Book,
    error: str = "",
    **context: object,
) -> HTMLResponse:
    """A notes page about `subject`: the notes, or a book that has none yet."""
    started = isinstance(subject, Reading)
    response = templates.TemplateResponse(
        request,
        f"notes_{name}.html",
        {
            "active": "more",
            "tab": tab,
            "title": subject.title,
            "reading": subject if started else None,
            "book_id": subject.book_id if isinstance(subject, Reading) else subject.id,
            "base": f"/reading/{subject.id}" if started else f"/books/{subject.id}/notes",
            "draft": f"{request.state.user.id}-{'r' if started else 'b'}{subject.id}",
            "error": error,
            **context,
        },
        status_code=400 if error else 200,
    )
    if error:  # the address bar must not end up on a POST-only URL
        response.headers["HX-Push-Url"] = "false"
    return response


def _setup_page(request: Request, subject: Reading | Book, error: str = "") -> HTMLResponse:
    return _page(request, "setup", "book", subject, error)


def _book_page(request: Request, subject: Reading | Book, error: str = "") -> HTMLResponse:
    rows = svc.chapter_rows(subject) if isinstance(subject, Reading) else []
    return _page(request, "book", "book", subject, error, rows=rows)


def _read_page(request: Request, reading: Reading, error: str = "") -> HTMLResponse:
    return _page(
        request,
        "read",
        "read",
        reading,
        error,
        thoughts=svc.chapter_thoughts(reading, reading.chapter),
        note=svc.chapter_note(reading, reading.chapter),
    )


def _chapter_page(
    request: Request, reading: Reading, number: int, *, edit: bool = False, error: str = ""
) -> HTMLResponse:
    note = svc.chapter_note(reading, number)
    recalled = note is not None and not note.skipped
    return _page(
        request,
        "chapter",
        "read",
        reading,
        error,
        number=number,
        note=note,
        asking=edit or not recalled,  # their thoughts stay hidden until they've answered
        thoughts=svc.chapter_thoughts(reading, number),
        is_last=0 < len(reading.titles) <= number,
    )


@router.get("/reading", response_class=HTMLResponse)
def my_reading(request: Request, db: Db, user: CurrentUser) -> HTMLResponse:
    context = {"active": "more", "readings": svc.my_readings(db, user)}
    return templates.TemplateResponse(request, "reading.html", context)


# --- From a book: open the notes on it, or start them ----------------------------------------


@router.get("/books/{book_id}/notes", response_model=None)
def open_notes(request: Request, db: Db, user: CurrentUser, book_id: int) -> Response:
    book = _book(db, book_id)
    reading = svc.find_reading(db, user, book)
    return _go(reading) if reading else _setup_page(request, book)


@router.get("/books/{book_id}/notes/book", response_model=None)
def open_feeling(request: Request, db: Db, user: CurrentUser, book_id: int) -> Response:
    book = _book(db, book_id)
    reading = svc.find_reading(db, user, book)
    return _go(reading, "/book") if reading else _book_page(request, book)


@router.post("/books/{book_id}/notes/setup", response_model=None)
def start_notes(
    request: Request,
    db: Db,
    user: CurrentUser,
    book_id: int,
    question: Field = "",
    titles: Field = "",
    chapter: Field = "",
) -> Response:
    book = _book(db, book_id)
    try:
        reading = svc.start(db, user, book)
        # Already started on another device? A blank field here must not erase what's saved.
        question, titles = question or reading.question, titles or reading.chapter_titles
        svc.save_setup(db, reading, question, titles, _number(chapter))
    except UserError as exc:
        db.rollback()  # don't leave empty notes behind
        return _setup_page(request, book, str(exc))
    return _go(reading)


@router.post("/books/{book_id}/notes/book", response_model=None)
def start_with_feeling(
    request: Request, db: Db, user: CurrentUser, book_id: int, feeling: Field = ""
) -> Response:
    book = _book(db, book_id)
    try:
        if not feeling.strip():
            raise UserError("Write a few words first.")
        reading = svc.start(db, user, book)
        svc.save_feeling(db, reading, feeling)
    except UserError as exc:
        db.rollback()
        return _book_page(request, book, str(exc))
    flash(request, "Saved.")
    return _go(reading, "/book")


# --- The notes themselves --------------------------------------------------------------------


@router.get("/reading/{reading_id}", response_class=HTMLResponse)
def read(request: Request, db: Db, user: CurrentUser, reading_id: int) -> HTMLResponse:
    return _read_page(request, _reading(db, user, reading_id))


@router.get("/reading/{reading_id}/setup", response_class=HTMLResponse)
def setup_form(request: Request, db: Db, user: CurrentUser, reading_id: int) -> HTMLResponse:
    return _setup_page(request, _reading(db, user, reading_id))


@router.post("/reading/{reading_id}/setup", response_model=None)
def save_setup(
    request: Request,
    db: Db,
    user: CurrentUser,
    reading_id: int,
    question: Field = "",
    titles: Field = "",
    chapter: Field = "",
) -> Response:
    reading = _reading(db, user, reading_id)
    try:
        svc.save_setup(db, reading, question, titles, _number(chapter))
    except UserError as exc:
        db.rollback()
        return _setup_page(request, reading, str(exc))
    return _go(reading)


@router.post("/reading/{reading_id}/chapter", response_model=None)
def set_chapter(
    request: Request, db: Db, user: CurrentUser, reading_id: int, chapter: Field = ""
) -> Response:
    reading = _reading(db, user, reading_id)
    try:
        svc.set_chapter(db, reading, _number(chapter))
    except UserError as exc:
        return _read_page(request, reading, str(exc))
    return _go(reading)


@router.post("/reading/{reading_id}/thoughts", response_model=None)
def add_thought(
    request: Request,
    db: Db,
    user: CurrentUser,
    reading_id: int,
    chapter: Field = "",
    page: Field = "",
    text: Field = "",
) -> Response:
    reading = _reading(db, user, reading_id)
    try:
        svc.add_thought(db, reading, _number(chapter), _number(page), text)
    except UserError as exc:
        return _read_page(request, reading, str(exc))
    flash(request, "Saved. Back to the book.")
    return _go(reading)


@router.post("/reading/{reading_id}/thoughts/{thought_id}/delete")
def delete_thought(
    request: Request, db: Db, user: CurrentUser, reading_id: int, thought_id: int
) -> RedirectResponse:
    reading = _reading(db, user, reading_id)
    if not svc.delete_thought(db, reading, thought_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Thought not found")
    flash(request, "Thought deleted.")
    return _go(reading)


@router.get("/reading/{reading_id}/chapters/{number}", response_class=HTMLResponse)
def chapter_page(
    request: Request, db: Db, user: CurrentUser, reading_id: int, number: int, edit: bool = False
) -> HTMLResponse:
    reading = _reading(db, user, reading_id)
    if not 1 <= number <= svc.MAX_CHAPTER:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chapter not found")
    return _chapter_page(request, reading, number, edit=edit)


@router.post("/reading/{reading_id}/chapters/{number}", response_model=None)
def finish_chapter(
    request: Request,
    db: Db,
    user: CurrentUser,
    reading_id: int,
    number: int,
    point: Field = "",
    reaction: Field = "",
    to_try: Field = "",
) -> Response:
    reading = _reading(db, user, reading_id)
    try:
        svc.finish_chapter(db, reading, number, point, reaction, to_try)
    except UserError as exc:
        return _chapter_page(request, reading, number, edit=True, error=str(exc))
    return _go(reading, f"/chapters/{number}")


@router.post("/reading/{reading_id}/chapters/{number}/skip", response_model=None)
def skip_chapter(
    request: Request, db: Db, user: CurrentUser, reading_id: int, number: int
) -> Response:
    reading = _reading(db, user, reading_id)
    try:
        svc.skip_chapter(db, reading, number)
        if 0 < len(reading.titles) <= number:
            return _go(reading, "/book")
        svc.set_chapter(db, reading, number + 1)
    except UserError as exc:
        return _read_page(request, reading, str(exc))
    return _go(reading)


@router.get("/reading/{reading_id}/recap", response_class=HTMLResponse)
def recap(request: Request, db: Db, user: CurrentUser, reading_id: int) -> HTMLResponse:
    reading = _reading(db, user, reading_id)
    notes = [c for c in reversed(reading.chapter_notes) if not c.skipped]
    return _page(request, "recap", "recap", reading, notes=notes)


@router.get("/reading/{reading_id}/book", response_class=HTMLResponse)
def book_page(request: Request, db: Db, user: CurrentUser, reading_id: int) -> HTMLResponse:
    return _book_page(request, _reading(db, user, reading_id))


@router.post("/reading/{reading_id}/book", response_model=None)
def save_feeling(
    request: Request, db: Db, user: CurrentUser, reading_id: int, feeling: Field = ""
) -> Response:
    reading = _reading(db, user, reading_id)
    try:
        svc.save_feeling(db, reading, feeling)
    except UserError as exc:
        return _book_page(request, reading, str(exc))
    flash(request, "Saved.")
    return _go(reading, "/book")


@router.post("/reading/{reading_id}/delete")
def delete_notes(request: Request, db: Db, user: CurrentUser, reading_id: int) -> RedirectResponse:
    svc.delete_notes(db, _reading(db, user, reading_id))
    flash(request, "Your notes on this book are deleted.")
    return RedirectResponse("/reading", status_code=status.HTTP_303_SEE_OTHER)
