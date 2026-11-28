"""Logged-in pages. Every route here requires a user and checks CSRF on POST."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.auth import require_user, verify_csrf
from app.templating import templates

router = APIRouter(dependencies=[Depends(require_user), Depends(verify_csrf)])


@router.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "index.html", {"active": "library"})
