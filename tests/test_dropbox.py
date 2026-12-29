import json
from urllib.parse import parse_qs, urlsplit

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.errors import UserError
from app.models import User
from app.services import dropbox, ebooks
from tests.conftest import get_csrf
from tests.epub_factory import make_epub

SECRET = "test-secret"  # matches the settings fixture


@pytest.fixture
def dropbox_app(app: FastAPI) -> FastAPI:
    app.state.settings.dropbox_app_key = "app-key"
    app.state.settings.dropbox_app_secret = "app-secret"
    return app


def _link(db: Session, user: User, refresh: str = "refresh-123") -> None:
    user.dropbox_token_enc = dropbox.encrypt_token(SECRET, refresh)
    user.dropbox_account = "Alice (alice@example.com)"
    db.commit()


# --- Helpers ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Apps/Rakuten Kobo/", "/Apps/Rakuten Kobo"),
        ("/Books", "/Books"),
        ("  /a//b ", "/a/b"),
        ("/", "/"),
    ],
)
def test_normalize_folder(raw: str, expected: str) -> None:
    assert dropbox.normalize_folder(raw) == expected


@pytest.mark.parametrize("raw", ["/a/../b", "/bad:name", "/x?y"])
def test_normalize_folder_rejects(raw: str) -> None:
    with pytest.raises(UserError):
        dropbox.normalize_folder(raw)


def test_token_encryption_roundtrip_and_key_change() -> None:
    enc = dropbox.encrypt_token(SECRET, "refresh-abc")
    assert "refresh-abc" not in enc
    assert dropbox.decrypt_token(SECRET, enc) == "refresh-abc"
    with pytest.raises(dropbox.DropboxAuthError):
        dropbox.decrypt_token("different-secret", enc)


def test_pkce_challenge_is_s256() -> None:
    import base64
    import hashlib

    pkce = dropbox.Pkce.create()
    expected = base64.urlsafe_b64encode(hashlib.sha256(pkce.verifier.encode()).digest()).rstrip(
        b"="
    )
    assert pkce.challenge == expected.decode() and 43 <= len(pkce.verifier) <= 128


# --- Linking -------------------------------------------------------------------------------------


def test_settings_page_when_not_configured(auth_client: TestClient) -> None:
    page = auth_client.get("/account/dropbox")
    assert "set up on this server yet" in page.text
    assert auth_client.get("/dropbox/connect", follow_redirects=False).status_code == 404


@respx.mock
def test_connect_and_callback(
    auth_client: TestClient, dropbox_app: FastAPI, db: Session, user: User
) -> None:
    redirect = auth_client.get("/dropbox/connect", follow_redirects=False)
    assert redirect.status_code == 303
    url = urlsplit(redirect.headers["location"])
    params = parse_qs(url.query)
    assert url.netloc == "www.dropbox.com"
    assert params["token_access_type"] == ["offline"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["scope"] == ["files.content.write account_info.read"]
    state = params["state"][0]

    token_route = respx.post(dropbox.TOKEN_URL).mock(
        side_effect=[
            respx.MockResponse(200, json={"refresh_token": "refresh-xyz", "access_token": "a1"}),
            respx.MockResponse(200, json={"access_token": "a2", "expires_in": 14400}),
        ]
    )
    respx.post(dropbox.ACCOUNT_URL).respond(
        json={"name": {"display_name": "Alice"}, "email": "alice@example.com"}
    )
    done = auth_client.get(f"/dropbox/callback?code=c0de&state={state}", follow_redirects=False)
    assert done.headers["location"] == "/account/dropbox"
    exchange = parse_qs(token_route.calls[0].request.content.decode())
    assert exchange["code"] == ["c0de"] and "code_verifier" in exchange
    db.refresh(user)
    assert user.dropbox_token_enc and "refresh-xyz" not in user.dropbox_token_enc
    assert dropbox.decrypt_token(SECRET, user.dropbox_token_enc) == "refresh-xyz"
    assert "Connected to Dropbox as Alice" in auth_client.get("/account/dropbox").text


def test_callback_rejects_wrong_state(
    auth_client: TestClient, dropbox_app: FastAPI, db: Session, user: User
) -> None:
    auth_client.get("/dropbox/connect", follow_redirects=False)
    page = auth_client.get("/dropbox/callback?code=c0de&state=forged")
    assert "wasn&#39;t valid" in page.text
    db.refresh(user)
    assert user.dropbox_token_enc is None


def test_callback_cancelled(auth_client: TestClient, dropbox_app: FastAPI) -> None:
    auth_client.get("/dropbox/connect", follow_redirects=False)
    assert "cancelled" in auth_client.get("/dropbox/callback?error=access_denied").text


def test_set_folder(auth_client: TestClient, dropbox_app: FastAPI, db: Session, user: User) -> None:
    token = get_csrf(auth_client, "/account/dropbox")
    auth_client.post(
        "/account/dropbox/folder", data={"folder": "Apps/PocketBook/", "csrf_token": token}
    )
    db.refresh(user)
    assert user.dropbox_folder == "/Apps/PocketBook"
    page = auth_client.post(
        "/account/dropbox/folder", data={"folder": "/../etc", "csrf_token": token}
    )
    assert "characters Dropbox doesn" in page.text


@respx.mock
def test_disconnect_revokes(
    auth_client: TestClient, dropbox_app: FastAPI, db: Session, user: User
) -> None:
    _link(db, user)
    respx.post(dropbox.TOKEN_URL).respond(json={"access_token": "a1"})
    revoke = respx.post(dropbox.REVOKE_URL).respond(json=None)
    token = get_csrf(auth_client, "/account/dropbox")
    auth_client.post("/account/dropbox/disconnect", data={"csrf_token": token})
    assert revoke.called
    db.refresh(user)
    assert user.dropbox_token_enc is None


# --- Sending -------------------------------------------------------------------------------------


def _ebook(app: FastAPI, db: Session, user: User) -> int:
    result = ebooks.store_ebook(db, app.state.settings.data_dir, make_epub(), "x.epub", user)
    assert result.book is not None
    return result.book.id


def _send(client: TestClient, book_id: int) -> str:
    token = get_csrf(client, f"/books/{book_id}")
    response = client.post(
        f"/books/{book_id}/dropbox", headers={"HX-Request": "true", "X-CSRF-Token": token}
    )
    assert response.status_code == 200
    return response.text


@respx.mock
def test_send_uploads_to_users_folder(
    auth_client: TestClient, dropbox_app: FastAPI, db: Session, user: User
) -> None:
    _link(db, user)
    user.dropbox_folder = "/Apps/PocketBook"
    db.commit()
    book_id = _ebook(dropbox_app, db, user)
    respx.post(dropbox.TOKEN_URL).respond(json={"access_token": "short-lived"})
    upload = respx.post(dropbox.UPLOAD_URL).respond(
        json={"path_display": "/Apps/PocketBook/The Left Hand of Darkness - Ursula K. Le Guin.epub"}
    )
    text = _send(auth_client, book_id)
    assert "Sent to Dropbox" in text and "/Apps/PocketBook/" in text
    request = upload.calls.last.request
    assert request.headers["Authorization"] == "Bearer short-lived"
    arg = json.loads(request.headers["Dropbox-API-Arg"])
    assert arg["path"] == "/Apps/PocketBook/The Left Hand of Darkness - Ursula K. Le Guin.epub"
    assert arg["mode"] == "add" and arg["autorename"] is True
    assert request.content[:2] == b"PK"


@respx.mock
def test_send_escapes_non_ascii_names(
    auth_client: TestClient, dropbox_app: FastAPI, db: Session, user: User
) -> None:
    _link(db, user)
    book_id = _ebook(dropbox_app, db, user)
    from app.models import Book

    book = db.get(Book, book_id)
    assert book is not None
    book.title = "Les Misérables"
    db.commit()
    respx.post(dropbox.TOKEN_URL).respond(json={"access_token": "t"})
    upload = respx.post(dropbox.UPLOAD_URL).respond(json={"path_display": "/Books/x.epub"})
    _send(auth_client, book_id)
    header = upload.calls.last.request.headers["Dropbox-API-Arg"]
    assert header.isascii() and "\\u00e9" in header


def test_send_when_not_linked(
    auth_client: TestClient, dropbox_app: FastAPI, db: Session, user: User
) -> None:
    assert "Connect Dropbox" in _send(auth_client, _ebook(dropbox_app, db, user))


@respx.mock
def test_revoked_link_is_forgotten(
    auth_client: TestClient, dropbox_app: FastAPI, db: Session, user: User
) -> None:
    _link(db, user)
    book_id = _ebook(dropbox_app, db, user)
    respx.post(dropbox.TOKEN_URL).respond(400, json={"error": "invalid_grant"})
    assert "reconnect" in _send(auth_client, book_id)
    db.refresh(user)
    assert user.dropbox_token_enc is None


@respx.mock
def test_full_dropbox_message(
    auth_client: TestClient, dropbox_app: FastAPI, db: Session, user: User
) -> None:
    _link(db, user)
    book_id = _ebook(dropbox_app, db, user)
    respx.post(dropbox.TOKEN_URL).respond(json={"access_token": "t"})
    respx.post(dropbox.UPLOAD_URL).respond(
        409, text='{"error_summary": "path/insufficient_space/"}'
    )
    assert "Dropbox is full" in _send(auth_client, book_id)


@respx.mock
def test_missing_write_permission_message(
    auth_client: TestClient,
    dropbox_app: FastAPI,
    db: Session,
    user: User,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _link(db, user)
    book_id = _ebook(dropbox_app, db, user)
    respx.post(dropbox.TOKEN_URL).respond(json={"access_token": "t"})
    # Dropbox's real reply when the app itself lacks the permission.
    respx.post(dropbox.UPLOAD_URL).respond(
        400,
        text='Error in call to API function "files/upload": Your app (ID: 1) is not permitted to '
        "access this endpoint because it does not have the required scope 'files.content.write'.",
    )
    result = _send(auth_client, book_id)
    assert "Turn on files.content.write" in result
    assert "Check the folder" not in result
    assert "required scope" in caplog.text


def test_send_hidden_when_dropbox_not_configured(
    auth_client: TestClient, app: FastAPI, db: Session, user: User
) -> None:
    book_id = _ebook(app, db, user)
    assert "Send to my Dropbox" not in auth_client.get(f"/books/{book_id}").text
    token = get_csrf(auth_client, f"/books/{book_id}")
    assert (
        auth_client.post(f"/books/{book_id}/dropbox", data={"csrf_token": token}).status_code == 404
    )
