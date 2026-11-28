"""Small logged-in pages that don't belong to a feature."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.routers.deps import PROTECTED
from app.templating import templates

router = APIRouter(dependencies=PROTECTED)


@router.get("/more", response_class=HTMLResponse)
def more(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "more.html", {"active": "more"})
