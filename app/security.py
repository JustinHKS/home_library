"""HTTP security: response headers and the real client IP behind Cloudflare."""

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from app.config import Settings

# Cover previews on the scan card load straight from the lookup sources (before the cover is
# cached locally), so those hosts are allowed for images.
_COVER_HOSTS = (
    # Open Library covers redirect to archive.org itself as well as its subdomains.
    "https://covers.openlibrary.org https://archive.org https://*.archive.org "
    "https://books.google.com https://*.googleusercontent.com"
)

CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",  # no inline JS anywhere (see static/js/app.js)
        "style-src 'self'",
        f"img-src 'self' data: blob: {_COVER_HOSTS}",
        "media-src 'self' blob:",  # camera preview
        "connect-src 'self'",
        "font-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "manifest-src 'self'",
    ]
)


def client_ip(request: Request) -> str:
    """The visitor's IP. Behind Cloudflare every request arrives from the tunnel, so the real
    address is in CF-Connecting-IP. Only trusted when TRUST_PROXY_HEADERS is on (the app port
    must then be reachable only through the tunnel, or anyone could forge the header)."""
    settings: Settings = request.app.state.settings
    if settings.trust_proxy_headers and (forwarded := request.headers.get("cf-connecting-ip")):
        return forwarded.strip()[:64]
    return request.client.host if request.client else "unknown"


def add_security_headers(app: FastAPI, settings: Settings) -> None:
    @app.middleware("http")
    async def _headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
        headers.setdefault("X-Frame-Options", "DENY")
        if settings.https_only:
            headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response
