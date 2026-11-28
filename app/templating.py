"""Shared Jinja2 environment. Every template gets `csrf_token` and `current_user`."""

from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.auth import csrf_token

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def _auth_context(request: Request) -> dict[str, Any]:
    return {
        "csrf_token": csrf_token(request),
        "current_user": getattr(request.state, "user", None),
    }


templates = Jinja2Templates(directory=TEMPLATES_DIR, context_processors=[_auth_context])
