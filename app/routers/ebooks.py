"""Ebooks: upload (admins), download, and "Send to my Dropbox" with per-user Dropbox linking."""

import secrets
from typing import Annotated

import anyio
from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from app.auth import AdminUser, CurrentUser, require_admin
from app.config import Settings
from app.errors import UserError
from app.models import Book, User
from app.routers.deps import PROTECTED, Db, HttpClient
from app.services import books as book_svc
from app.services import dropbox
from app.services import ebooks as svc
from app.templating import flash, templates

router = APIRouter(dependencies=PROTECTED)
MAX_FILES_PER_UPLOAD = 20
_OAUTH_KEY = "dropbox_oauth"


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _ebook(db: Db, book_id: int) -> Book:
    book = book_svc.get_book(db, book_id)
    if book is None or not book.is_ebook:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ebook not found")
    return book


# --- Upload (admins) ------------------------------------------------------------------------


@router.get("/ebooks/upload", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
def upload_form(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "ebook_upload.html", {"active": "add"})


@router.post("/ebooks/upload", response_class=HTMLResponse)
async def upload(
    request: Request, db: Db, admin: AdminUser, http: HttpClient, background: BackgroundTasks
) -> HTMLResponse:
    settings = _settings(request)
    form = await request.form(max_files=MAX_FILES_PER_UPLOAD)
    files = [f for f in form.getlist("files") if isinstance(f, UploadFile) and f.filename]
    results: list[svc.UploadResult] = []
    for upload_file in files:
        filename = upload_file.filename or "ebook.epub"
        if not filename.lower().endswith(".epub"):
            results.append(
                svc.UploadResult(filename=filename, error="Only .epub files are supported.")
            )
            continue
        data = await upload_file.read(svc.MAX_EBOOK_BYTES + 1)
        # Parsing and cover resizing are CPU-bound: keep the event loop free.
        result = await anyio.to_thread.run_sync(
            svc.store_ebook, db, settings.data_dir, data, filename, admin
        )
        results.append(result)
        if result.book and result.book.isbn13:
            background.add_task(
                svc.enrich_from_lookup,
                request.app.state.sessionmaker,
                http,
                settings.data_dir,
                result.book.id,
                settings.google_books_api_key,
            )
    status_code = 200 if files else status.HTTP_400_BAD_REQUEST
    context = {"active": "add", "results": results, "no_files": not files}
    return templates.TemplateResponse(
        request, "ebook_upload.html", context, status_code=status_code
    )


# --- Download --------------------------------------------------------------------------------


@router.get("/books/{book_id}/download")
def download(request: Request, db: Db, book_id: int) -> FileResponse:
    book = _ebook(db, book_id)
    path = svc.ebook_file(_settings(request).data_dir, book.id)
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ebook file is missing")
    return FileResponse(path, media_type="application/epub+zip", filename=svc.download_name(book))


# --- Send to Dropbox ---------------------------------------------------------------------------


def _send_result(request: Request, **context: object) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/dropbox_result.html", context)


def _forget_dropbox(db: Db, user: User) -> None:
    user.dropbox_token_enc = None
    user.dropbox_account = None
    db.commit()


@router.post("/books/{book_id}/dropbox", response_class=HTMLResponse)
async def send_to_dropbox(
    request: Request, db: Db, user: CurrentUser, http: HttpClient, book_id: int
) -> HTMLResponse:
    settings = _settings(request)
    if not settings.dropbox_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Dropbox isn't set up")
    book = _ebook(db, book_id)
    if not user.dropbox_token_enc:
        return _send_result(request, state="not_connected")
    path = svc.ebook_file(settings.data_dir, book.id)
    if not path.is_file():
        return _send_result(request, state="error", message="The ebook file is missing.")
    folder = user.dropbox_folder or settings.dropbox_default_folder
    try:
        refresh = dropbox.decrypt_token(settings.secret_key, user.dropbox_token_enc)
        token = await dropbox.access_token(
            http, settings.dropbox_app_key or "", settings.dropbox_app_secret or "", refresh
        )
        content = await anyio.Path(path).read_bytes()
        saved = await dropbox.upload(http, token, folder, svc.download_name(book), content)
    except dropbox.DropboxAuthError as exc:
        _forget_dropbox(db, user)
        return _send_result(request, state="not_connected", message=str(exc))
    except dropbox.DropboxError as exc:
        return _send_result(request, state="error", message=str(exc))
    return _send_result(request, state="sent", path=saved)


# --- Linking a Dropbox account ------------------------------------------------------------------


def _redirect_uri(request: Request) -> str:
    settings = _settings(request)
    base = (settings.public_base_url or str(request.base_url)).rstrip("/")
    return f"{base}/dropbox/callback"


@router.get("/account/dropbox", response_class=HTMLResponse)
def dropbox_settings(request: Request, user: CurrentUser) -> HTMLResponse:
    settings = _settings(request)
    context = {
        "active": "more",
        "enabled": settings.dropbox_enabled,
        "folder": user.dropbox_folder or settings.dropbox_default_folder,
        "redirect_uri": _redirect_uri(request),
    }
    return templates.TemplateResponse(request, "dropbox_settings.html", context)


@router.get("/dropbox/connect")
def dropbox_connect(request: Request) -> RedirectResponse:
    settings = _settings(request)
    if not settings.dropbox_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Dropbox isn't set up")
    pkce = dropbox.Pkce.create()
    state = secrets.token_urlsafe(24)
    request.session[_OAUTH_KEY] = {"state": state, "verifier": pkce.verifier}
    url = dropbox.authorize_url(settings.dropbox_app_key or "", _redirect_uri(request), state, pkce)
    return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)


@router.get("/dropbox/callback")
async def dropbox_callback(
    request: Request,
    db: Db,
    user: CurrentUser,
    http: HttpClient,
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    settings = _settings(request)
    pending = request.session.pop(_OAUTH_KEY, None)
    back = RedirectResponse("/account/dropbox", status_code=status.HTTP_303_SEE_OTHER)
    if error:
        flash(request, "Dropbox connection was cancelled.", "info")
        return back
    # The state ties this callback to the connect request this browser started (CSRF).
    if (
        not settings.dropbox_enabled
        or not isinstance(pending, dict)
        or not code
        or not secrets.compare_digest(str(pending.get("state", "")), state)
    ):
        flash(
            request, "That Dropbox sign-in link wasn't valid. Please try connecting again.", "error"
        )
        return back
    try:
        refresh = await dropbox.exchange_code(
            http,
            settings.dropbox_app_key or "",
            settings.dropbox_app_secret or "",
            code,
            _redirect_uri(request),
            str(pending["verifier"]),
        )
        token = await dropbox.access_token(
            http, settings.dropbox_app_key or "", settings.dropbox_app_secret or "", refresh
        )
        name = await dropbox.account_name(http, token)
    except dropbox.DropboxError as exc:
        flash(request, str(exc), "error")
        return back
    user.dropbox_token_enc = dropbox.encrypt_token(settings.secret_key, refresh)
    user.dropbox_account = name[:200]
    db.commit()
    flash(request, f"Connected to Dropbox as {name}.")
    return back


@router.post("/account/dropbox/folder")
def set_folder(
    request: Request, db: Db, user: CurrentUser, folder: Annotated[str, Form()]
) -> Response:
    try:
        user.dropbox_folder = dropbox.normalize_folder(folder)
    except UserError as exc:
        flash(request, str(exc), "error")
        return RedirectResponse("/account/dropbox", status_code=status.HTTP_303_SEE_OTHER)
    db.commit()
    flash(request, f"Ebooks will be sent to {user.dropbox_folder}.")
    return RedirectResponse("/account/dropbox", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/account/dropbox/disconnect")
async def disconnect(
    request: Request, db: Db, user: CurrentUser, http: HttpClient
) -> RedirectResponse:
    settings = _settings(request)
    if user.dropbox_token_enc and settings.dropbox_enabled:
        try:
            refresh = dropbox.decrypt_token(settings.secret_key, user.dropbox_token_enc)
            token = await dropbox.access_token(
                http, settings.dropbox_app_key or "", settings.dropbox_app_secret or "", refresh
            )
            await dropbox.revoke(http, token)
        except dropbox.DropboxError:
            pass  # already invalid; forgetting it locally is enough
    _forget_dropbox(db, user)
    flash(request, "Dropbox disconnected.")
    return RedirectResponse("/account/dropbox", status_code=status.HTTP_303_SEE_OTHER)
