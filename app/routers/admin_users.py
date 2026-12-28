"""Admin: manage users (grant/remove admin, delete)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import AdminUser, require_admin, verify_csrf
from app.errors import UserError
from app.models import User
from app.routers.deps import Db
from app.services import users as svc
from app.templating import flash, templates

router = APIRouter(
    prefix="/admin/users", dependencies=[Depends(require_admin), Depends(verify_csrf)]
)


def _get(db: Db, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return user


def _back() -> RedirectResponse:
    return RedirectResponse("/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@router.get("", response_class=HTMLResponse)
def list_page(request: Request, db: Db) -> HTMLResponse:
    context = {"active": "more", "users": svc.list_users_with_counts(db)}
    context["cloudflare"] = request.app.state.settings.cloudflare_login_enabled
    return templates.TemplateResponse(request, "admin_users.html", context)


@router.post("/{user_id}/admin")
def make_admin(request: Request, db: Db, admin: AdminUser, user_id: int) -> RedirectResponse:
    target = _get(db, user_id)
    try:
        svc.set_admin(db, admin, target, True)
        flash(request, f"{target.username} is now an admin.")
    except UserError as exc:
        flash(request, str(exc), "error")
    return _back()


@router.post("/{user_id}/member")
def make_member(request: Request, db: Db, admin: AdminUser, user_id: int) -> RedirectResponse:
    target = _get(db, user_id)
    try:
        svc.set_admin(db, admin, target, False)
        flash(request, f"{target.username} is no longer an admin.")
    except UserError as exc:
        flash(request, str(exc), "error")
    return _back()


@router.post("/{user_id}/email")
def set_email(
    request: Request, db: Db, user_id: int, email: Annotated[str, Form()] = ""
) -> RedirectResponse:
    target = _get(db, user_id)
    try:
        svc.set_email(db, target, email)
        flash(request, f"Saved {target.username}'s Cloudflare email.")
    except UserError as exc:
        flash(request, str(exc), "error")
    return _back()


@router.post("/{user_id}/delete")
def delete(request: Request, db: Db, admin: AdminUser, user_id: int) -> RedirectResponse:
    target = _get(db, user_id)
    name = target.username
    try:
        svc.delete_user(db, admin, target)
        flash(request, f"Deleted {name}. Books they added are kept; their reading notes are gone.")
    except UserError as exc:
        flash(request, str(exc), "error")
    return _back()
