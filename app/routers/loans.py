"""Borrow a book, return it (with a suggested shelf), and see who has what."""

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.auth import CurrentUser
from app.errors import UserError
from app.models import Book, Location
from app.routers.deps import PROTECTED, Db
from app.services import books as book_svc
from app.services import loans as svc
from app.services import locations as location_svc
from app.templating import flash, templates

router = APIRouter(dependencies=PROTECTED)


def _book(db: Db, book_id: int) -> Book:
    book = book_svc.get_book(db, book_id)
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Book not found")
    return book


def _to_book(book: Book) -> RedirectResponse:
    return RedirectResponse(f"/books/{book.id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/books/{book_id}/borrow")
async def borrow(request: Request, db: Db, user: CurrentUser, book_id: int) -> RedirectResponse:
    book = _book(db, book_id)
    form = await request.form()
    try:
        loan = svc.borrow(
            db, book, user, str(form.get("guest_name", "")), lend=form.get("lend") == "1"
        )
    except UserError as exc:
        flash(request, str(exc), "error")
        return _to_book(book)
    if loan.guest_name:
        flash(request, f"Lent to {loan.guest_name}. Return it here when it's back.")
    else:
        flash(request, "It's marked as with you. Enjoy! Return it here when you're done.")
    return _to_book(book)


def _return_page(
    request: Request, db: Db, book: Book, *, error: str = "", status_code: int = 200
) -> HTMLResponse:
    locations = location_svc.list_locations(db)
    suggestion = svc.suggest_shelf(db, book, locations)
    wanted = suggestion.location_id if suggestion else None
    context = {
        "active": "library",
        "book": book,
        "loan": book.current_loan,
        "locations": locations,
        "suggestion": suggestion,
        "suggested": next((loc for loc in locations if loc.id == wanted), None),
        "error": error,
    }
    return templates.TemplateResponse(request, "book_return.html", context, status_code=status_code)


@router.get("/books/{book_id}/return", response_model=None)
def return_form(request: Request, db: Db, book_id: int) -> Response:
    book = _book(db, book_id)
    if book.current_loan is None:
        flash(request, "This book isn't borrowed.")
        return _to_book(book)
    return _return_page(request, db, book)


@router.post("/books/{book_id}/return", response_model=None)
async def return_book(request: Request, db: Db, user: CurrentUser, book_id: int) -> Response:
    book = _book(db, book_id)
    form = await request.form()
    raw = str(form.get("location_id", ""))
    location = None
    if raw:
        location_id = book_svc.parse_id(raw)
        location = db.get(Location, location_id) if location_id else None
        if location is None:
            return _return_page(
                request, db, book, error="Choose a shelf from the list.", status_code=400
            )
    loan_id = book_svc.parse_id(str(form.get("loan_id", "")))
    try:
        svc.return_book(db, book, user, location, loan_id)
    except UserError as exc:
        flash(request, str(exc), "error")
        return _to_book(book)
    where = f"It goes on {location.label}." if location else "It has no shelf yet."
    flash(request, f"Returned. {where}")
    return _to_book(book)


@router.get("/loans", response_class=HTMLResponse)
def loans_page(request: Request, db: Db, user: CurrentUser) -> HTMLResponse:
    out = svc.open_loans(db)
    context = {
        "active": "more",
        "mine": [loan for loan in out if loan.borrower_id == user.id and not loan.guest_name],
        "others": [loan for loan in out if loan.borrower_id != user.id or loan.guest_name],
        "returned": svc.recent_returns(db),
    }
    return templates.TemplateResponse(request, "loans.html", context)
