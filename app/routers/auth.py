"""Login and logout pages."""

import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.auth import (
    CurrentUser,
    LoginRateLimiter,
    authenticate,
    log_in,
    log_out,
    normalize_username,
    safe_next,
    verify_csrf,
)
from app.db import get_db
from app.errors import UserError
from app.routers.deps import HttpClient
from app.security import client_ip
from app.services import cloudflare
from app.services.dropbox import Pkce
from app.services.invites import InviteError, accept_invite
from app.services.users import get_user_by_email
from app.templating import templates

router = APIRouter(dependencies=[Depends(verify_csrf)])

_OIDC_KEY = "cloudflare_login"
INVITE_KEY = "cloudflare_invite"  # set by routers/invites.py: {"token", "username"}


def _login_page(
    request: Request,
    context: dict[str, object],
    status_code: int = status.HTTP_200_OK,
    *,
    password: bool = False,
) -> HTMLResponse:
    """With Cloudflare sign-in on, the password form is only for admins, at /login?password=1."""
    cloudflare_on = request.app.state.settings.cloudflare_login_enabled
    context["cloudflare"] = cloudflare_on
    context["password"] = password or not cloudflare_on
    return templates.TemplateResponse(request, "login.html", context, status_code=status_code)


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/", password: str = "") -> HTMLResponse:
    return _login_page(request, {"next": safe_next(next)}, password=bool(password))


@router.post("/login", response_model=None)
def login(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    next: Annotated[str, Form()] = "/",
) -> Response:
    limiter: LoginRateLimiter = request.app.state.login_limiter
    ip_limiter: LoginRateLimiter = request.app.state.ip_login_limiter
    username = normalize_username(username)
    key = username
    ip = client_ip(request)
    context: dict[str, object] = {"next": safe_next(next), "username": username}

    # Two limits: per username (protects each account) and per IP (stops one visitor from
    # trying passwords across many usernames).
    if not ip_limiter.try_acquire(ip) or not limiter.try_acquire(key):
        context["error"] = "Too many failed attempts. Try again in a few minutes."
        return _login_page(request, context, status.HTTP_429_TOO_MANY_REQUESTS, password=True)

    user = authenticate(db, username, password)
    # With Cloudflare sign-in on, a password only works for admins.
    if user is None or (request.app.state.settings.cloudflare_login_enabled and not user.is_admin):
        context["error"] = "Incorrect username or password."
        return _login_page(request, context, status.HTTP_401_UNAUTHORIZED, password=True)

    # The username limit is cleared. The IP limit only gives back this successful attempt:
    # resetting it would let anyone with a valid account log in between guesses to bypass it,
    # while counting successes would lock out a household sharing one address.
    limiter.reset(key)
    ip_limiter.refund(ip)
    log_in(request, user)
    return RedirectResponse(safe_next(next), status_code=status.HTTP_303_SEE_OTHER)


def _redirect_uri(request: Request) -> str:
    base = request.app.state.settings.public_base_url or str(request.base_url)
    return f"{base.rstrip('/')}/login/cloudflare/callback"


@router.get("/login/cloudflare")
def cloudflare_start(request: Request, next: str = "/") -> RedirectResponse:
    settings = request.app.state.settings
    if not settings.cloudflare_login_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cloudflare sign-in isn't set up")
    pkce, state, nonce = Pkce.create(), secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    request.session[_OIDC_KEY] = {
        "state": state,
        "nonce": nonce,
        "verifier": pkce.verifier,
        "next": safe_next(next),
    }
    url = cloudflare.authorize_url(
        settings.cloudflare_login_issuer.rstrip("/"),
        settings.cloudflare_login_client_id,
        _redirect_uri(request),
        state,
        nonce,
        pkce,
    )
    return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)


@router.get("/login/cloudflare/callback", response_model=None)
async def cloudflare_callback(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    http: HttpClient,
    code: str = "",
    state: str = "",
) -> Response:
    settings = request.app.state.settings
    pending = request.session.pop(_OIDC_KEY, None)
    invite = request.session.pop(INVITE_KEY, None)
    # The state ties this callback to the sign-in this browser started (login CSRF).
    if (
        not settings.cloudflare_login_enabled
        or not isinstance(pending, dict)
        or not code
        or not secrets.compare_digest(str(pending["state"]).encode(), state.encode())
    ):
        error = "Cloudflare sign-in didn't work. Please try again."
        return _login_page(request, {"next": "/", "error": error}, status.HTTP_400_BAD_REQUEST)
    context: dict[str, object] = {"next": pending["next"]}
    try:
        email = await cloudflare.signed_in_email(
            http,
            settings.cloudflare_login_issuer.rstrip("/"),
            settings.cloudflare_login_client_id,
            settings.cloudflare_login_client_secret,
            code,
            _redirect_uri(request),
            pending["verifier"],
            pending["nonce"],
        )
    except cloudflare.CloudflareError as exc:
        return _login_page(request, {**context, "error": str(exc)}, status.HTTP_400_BAD_REQUEST)
    user = get_user_by_email(db, email)
    if user is None and isinstance(invite, dict):
        try:
            user = accept_invite(
                db, invite["token"], invite["username"], secrets.token_urlsafe(32), email=email
            )
        except (InviteError, UserError) as exc:
            db.rollback()
            error = f"{exc} Open your invite link again."
            return _login_page(request, {**context, "error": error}, status.HTTP_400_BAD_REQUEST)
    if user is None:
        context["error"] = f"No account here uses {email}. Ask whoever runs this library to add it."
        return _login_page(request, context, status.HTTP_403_FORBIDDEN)
    log_in(request, user)
    return RedirectResponse(pending["next"], status_code=status.HTTP_303_SEE_OTHER)


@router.post("/logout")
def logout(request: Request, _user: CurrentUser) -> RedirectResponse:
    log_out(request)
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
