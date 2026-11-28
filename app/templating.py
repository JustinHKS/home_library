"""Shared Jinja2 environment and small helpers every page uses.

Every template gets `csrf_token`, `current_user` and `flashes` (one-time notices), plus
`static_url()` for cache-busted asset links.
"""

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.auth import csrf_token

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"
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
    if "session" not in request.scope:
        # The 500 handler runs outside SessionMiddleware: render without session features.
        return {"csrf_token": "", "current_user": None, "flashes": []}
    return {
        "csrf_token": csrf_token(request),
        "current_user": getattr(request.state, "user", None),
        "flashes": _pop_flashes(request),
    }


def _dict_without_empty(params: dict[str, Any]) -> dict[str, Any]:
    """Drop empty and default query parameters so URLs stay short (`/?genre=3`)."""
    defaults = {"sort": "recent", "page": 1}
    return {k: v for k, v in params.items() if v not in ("", None) and defaults.get(k) != v}


def _copy_places(copies: list[Any]) -> str:
    """'2 on Study > A > 1, 1 with no location' for duplicate-ISBN warnings."""
    counts: dict[str, int] = {}
    for book in copies:
        if getattr(book, "is_ebook", False):
            place = "as an eBook"
        elif book.location:
            place = f"on {book.location.label}"
        else:
            place = "with no location"
        counts[place] = counts.get(place, 0) + 1
    return ", ".join(f"{n} {place}" for place, n in counts.items())


@lru_cache(maxsize=256)
def _fingerprint(file: Path, mtime_ns: int, size: int) -> str:
    """First 10 hex chars of the file's SHA-256. `mtime_ns` and `size` are only part of the
    cache key, so an edited file (dev, --reload) gets a new fingerprint."""
    return hashlib.sha256(file.read_bytes()).hexdigest()[:10]


def static_url(path: str) -> str:
    """`/static/<path>?v=<content hash>`.

    Cloudflare and browsers cache CSS and JS for hours (Cloudflare's default 4 h browser
    TTL), so after a deploy phones kept the old stylesheet. A URL that changes whenever the
    file's contents change can't be served stale: no cache has seen it before."""
    file = (STATIC_DIR / path).resolve()
    if not file.is_relative_to(STATIC_DIR) or not file.is_file():
        raise ValueError(f"No static file {path!r}")
    stat = file.stat()
    return f"/static/{path}?v={_fingerprint(file, stat.st_mtime_ns, stat.st_size)}"


templates = Jinja2Templates(directory=TEMPLATES_DIR, context_processors=[_common_context])
templates.env.filters["dict_without_empty"] = _dict_without_empty
templates.env.filters["copy_places"] = _copy_places
templates.env.globals["static_url"] = static_url
