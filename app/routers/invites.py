"""Invitations: admin pages to create/revoke links, and the public sign-up page behind a link."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.auth import AdminUser, log_in, require_admin, verify_csrf
from app.config import Settings
from app.db import get_db
from app.errors import UserError
from app.services import invites
from app.services.users import USERNAME_RULES
from app.templating import templates

Db = Annotated[Session, Depends(get_db)]

admin_router = APIRouter(
    prefix="/admin/invites", dependencies=[Depends(require_admin), Depends(verify_csrf)]
)
public_router = APIRouter(prefix="/invite", dependencies=[Depends(verify_csrf)])


def _invite_url(request: Request, token: str) -> str:
    settings: Settings = request.app.state.settings
    base = (settings.public_base_url or str(request.base_url)).rstrip("/")
    return f"{base}/invite/{token}"


def _admin_page(
    request: Request, db: Session, status_code: int = 200, **extra: object
) -> HTMLResponse:
    context = {
        "active": "invites",
        "invites": invites.list_invites(db),
        "default_days": invites.DEFAULT_EXPIRY_DAYS,
        "max_days": invites.MAX_EXPIRY_DAYS,
        **extra,
    }
    return templates.TemplateResponse(request, "invites.html", context, status_code=status_code)


@admin_router.get("", response_class=HTMLResponse)
def list_page(request: Request, db: Db) -> HTMLResponse:
    return _admin_page(request, db)


@admin_router.post("", response_class=HTMLResponse)
def create(
    request: Request,
    db: Db,
    admin: AdminUser,
    label: Annotated[str, Form()] = "",
    days: Annotated[int, Form()] = invites.DEFAULT_EXPIRY_DAYS,
) -> HTMLResponse:
    try:
        invite, token = invites.create_invite(db, admin, label, days)
    except UserError as exc:
        return _admin_page(request, db, status.HTTP_400_BAD_REQUEST, error=str(exc))
    # The token is only known now; the page shows the link once, with a copy button.
    return _admin_page(request, db, new_link=_invite_url(request, token), new_invite=invite)


@admin_router.post("/{invite_id}/revoke")
def revoke(invite_id: int, db: Db) -> RedirectResponse:
    invites.revoke_invite(db, invite_id)
    return RedirectResponse("/admin/invites", status_code=status.HTTP_303_SEE_OTHER)


@public_router.get("/{token}", response_class=HTMLResponse)
def signup_form(request: Request, token: str, db: Db) -> HTMLResponse:
    if invites.find_usable(db, token) is None:
        return templates.TemplateResponse(
            request, "invite_invalid.html", status_code=status.HTTP_410_GONE
        )
    return templates.TemplateResponse(
        request, "invite_accept.html", {"token": token, "username_rules": USERNAME_RULES}
    )


@public_router.post("/{token}", response_model=None)
def signup(
    request: Request,
    token: str,
    db: Db,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    password_confirm: Annotated[str, Form()],
) -> Response:
    context = {"token": token, "username": username, "username_rules": USERNAME_RULES}
    try:
        if password != password_confirm:
            raise UserError("Passwords don't match.")
        user = invites.accept_invite(db, token, username, password)
    except invites.InviteError:
        return templates.TemplateResponse(
            request, "invite_invalid.html", status_code=status.HTTP_410_GONE
        )
    except UserError as exc:
        db.rollback()
        context["error"] = str(exc)
        return templates.TemplateResponse(
            request, "invite_accept.html", context, status_code=status.HTTP_400_BAD_REQUEST
        )
    log_in(request, user)
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
