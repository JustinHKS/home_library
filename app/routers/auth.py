"""Login and logout pages."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, status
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
from app.templating import templates

router = APIRouter(dependencies=[Depends(verify_csrf)])


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/") -> HTMLResponse:
    return templates.TemplateResponse(request, "login.html", {"next": safe_next(next)})


@router.post("/login", response_model=None)
def login(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    next: Annotated[str, Form()] = "/",
) -> Response:
    limiter: LoginRateLimiter = request.app.state.login_limiter
    username = normalize_username(username)
    key = username
    context = {"next": safe_next(next), "username": username}

    if not limiter.try_acquire(key):
        context["error"] = "Too many failed attempts. Try again in a few minutes."
        return templates.TemplateResponse(
            request, "login.html", context, status_code=status.HTTP_429_TOO_MANY_REQUESTS
        )

    user = authenticate(db, username, password)
    if user is None:
        context["error"] = "Incorrect username or password."
        return templates.TemplateResponse(
            request, "login.html", context, status_code=status.HTTP_401_UNAUTHORIZED
        )

    limiter.reset(key)
    log_in(request, user)
    return RedirectResponse(safe_next(next), status_code=status.HTTP_303_SEE_OTHER)


@router.post("/logout")
def logout(request: Request, _user: CurrentUser) -> RedirectResponse:
    log_out(request)
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
