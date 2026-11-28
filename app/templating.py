"""Shared Jinja2 environment and small helpers every page uses.

Every template gets `csrf_token`, `current_user` and `flashes` (one-time notices).
"""

from pathlib import Path
from typing import Any, Literal

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.auth import csrf_token

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
_FLASH_KEY = "_flashes"

FlashCategory = Literal["success", "error", "info"]


def flash(request: Request, message: str, category: FlashCategory = "success") -> None:
    """Queue a notice for the next page render (survives a redirect)."""
    queued: list[list[str]] = request.session.setdefault(_FLASH_KEY, [])
    queued.append([category, message])
    request.session[_FLASH_KEY] = queued  # reassign so the session knows it changed


def _pop_flashes(request: Request) -> list[list[str]]:
    flashes: list[list[str]] = request.session.pop(_FLASH_KEY, [])
    return flashes


def _common_context(request: Request) -> dict[str, Any]:
    return {
        "csrf_token": csrf_token(request),
        "current_user": getattr(request.state, "user", None),
        "flashes": _pop_flashes(request),
    }


def _dict_without_empty(params: dict[str, Any]) -> dict[str, Any]:
    """Drop empty and default query parameters so URLs stay short (`/?genre=3`)."""
    defaults = {"sort": "recent", "page": 1}
    return {k: v for k, v in params.items() if v not in ("", None) and defaults.get(k) != v}


templates = Jinja2Templates(directory=TEMPLATES_DIR, context_processors=[_common_context])
templates.env.filters["dict_without_empty"] = _dict_without_empty
