"""Send ebooks to a user's own Dropbox, so their e-reader picks them up.

Each user links their Dropbox once with OAuth 2 (authorization code + PKCE, offline access).
We keep only the long-lived *refresh token*, encrypted at rest with a key derived from
SECRET_KEY; short-lived access tokens are fetched when needed and never stored.

The Dropbox app must use "Full Dropbox" access, because e-readers sync their *own* folder
(e.g. /Apps/Rakuten Kobo), which a sandboxed "App folder" app can't write to. We request only
the scopes we need: write files, and read the account name to show who is linked.
"""

import base64
import contextlib
import hashlib
import json
import logging
import re
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken

from app.errors import UserError

logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://www.dropbox.com/oauth2/authorize"
TOKEN_URL = "https://api.dropboxapi.com/oauth2/token"  # noqa: S105 (a URL, not a secret)
REVOKE_URL = "https://api.dropboxapi.com/2/auth/token/revoke"
ACCOUNT_URL = "https://api.dropboxapi.com/2/users/get_current_account"
UPLOAD_URL = "https://content.dropboxapi.com/2/files/upload"
SCOPES = "files.content.write account_info.read"
MAX_SIMPLE_UPLOAD = 150 * 1024 * 1024  # larger files need upload sessions (ebooks never are)


class DropboxError(UserError):
    """Something went wrong talking to Dropbox (message is safe to show)."""


class DropboxAuthError(DropboxError):
    """The link is no longer valid (revoked, expired or undecryptable); reconnect."""


@dataclass
class Pkce:
    verifier: str
    challenge: str

    @classmethod
    def create(cls) -> "Pkce":
        verifier = secrets.token_urlsafe(64)[:96]
        digest = hashlib.sha256(verifier.encode()).digest()
        return cls(verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode())


# --- Token encryption ------------------------------------------------------------------------


def _fernet(secret_key: str) -> Fernet:
    key = hashlib.sha256(f"dropbox-token:{secret_key}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_token(secret_key: str, token: str) -> str:
    return _fernet(secret_key).encrypt(token.encode()).decode()


def decrypt_token(secret_key: str, encrypted: str) -> str:
    try:
        return _fernet(secret_key).decrypt(encrypted.encode()).decode()
    except InvalidToken:
        # SECRET_KEY changed since linking: the stored token can't be recovered.
        raise DropboxAuthError("Your Dropbox link has expired. Please reconnect.") from None


# --- Folder and file names ------------------------------------------------------------------


def normalize_folder(raw: str) -> str:
    """'/Apps/Rakuten Kobo' style path: leading slash, no trailing slash, no '..'."""
    parts = [p.strip() for p in raw.replace("\\", "/").split("/") if p.strip()]
    if any(p in (".", "..") for p in parts) or any(
        re.search(r'[<>:"|?*\x00-\x1f]', p) for p in parts
    ):
        raise UserError("That folder name contains characters Dropbox doesn't allow.")
    folder = "/" + "/".join(parts)
    if len(folder) > 300:
        raise UserError("That folder path is too long.")
    return folder


# --- OAuth ------------------------------------------------------------------------------------


def authorize_url(app_key: str, redirect_uri: str, state: str, pkce: Pkce) -> str:
    params = {
        "client_id": app_key,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": pkce.challenge,
        "code_challenge_method": "S256",
        "token_access_type": "offline",  # we want a refresh token
        "scope": SCOPES,
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


async def _post(client: httpx.AsyncClient, url: str, **kwargs: object) -> httpx.Response:
    try:
        return await client.post(url, **kwargs)  # type: ignore[arg-type]
    except httpx.HTTPError:
        raise DropboxError("Couldn't reach Dropbox. Try again in a moment.") from None


def _json(response: httpx.Response) -> dict[str, Any]:
    """The response body as a JSON object; a malformed body is a Dropbox problem, not a crash."""
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise DropboxError("Dropbox sent an unexpected reply. Try again in a moment.")
    return data


async def exchange_code(
    client: httpx.AsyncClient,
    app_key: str,
    app_secret: str,
    code: str,
    redirect_uri: str,
    verifier: str,
) -> str:
    """Trade the authorization code for a refresh token."""
    response = await _post(
        client,
        TOKEN_URL,
        data={
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        auth=(app_key, app_secret),
    )
    if response.status_code != 200:
        raise DropboxError("Dropbox didn't accept the sign-in. Please try connecting again.")
    refresh = _json(response).get("refresh_token")
    if not refresh:
        raise DropboxError("Dropbox didn't grant offline access. Please try again.")
    return str(refresh)


async def access_token(
    client: httpx.AsyncClient, app_key: str, app_secret: str, refresh_token: str
) -> str:
    response = await _post(
        client,
        TOKEN_URL,
        data={"grant_type": "refresh_token", "refresh_token": refresh_token},
        auth=(app_key, app_secret),
    )
    if response.status_code in (400, 401):
        raise DropboxAuthError("Your Dropbox link has expired. Please reconnect.")
    if response.status_code != 200:
        raise DropboxError("Dropbox is having trouble right now. Try again in a moment.")
    token = _json(response).get("access_token")
    if not token:
        raise DropboxError("Dropbox sent an unexpected reply. Try again in a moment.")
    return str(token)


async def account_name(client: httpx.AsyncClient, token: str) -> str:
    response = await _post(client, ACCOUNT_URL, headers={"Authorization": f"Bearer {token}"})
    if response.status_code != 200:
        return "Dropbox account"
    try:
        data = _json(response)
    except DropboxError:
        return "Dropbox account"
    name_info = data.get("name")
    name = (name_info.get("display_name") if isinstance(name_info, dict) else None) or (
        "Dropbox account"
    )
    email = data.get("email")
    return f"{name} ({email})" if email else str(name)


async def revoke(client: httpx.AsyncClient, token: str) -> None:
    with contextlib.suppress(httpx.HTTPError):  # best effort; we forget the token anyway
        await client.post(REVOKE_URL, headers={"Authorization": f"Bearer {token}"})


async def upload(
    client: httpx.AsyncClient, token: str, folder: str, filename: str, content: bytes
) -> str:
    """Upload a file; returns the path Dropbox stored it at (renamed if the name was taken)."""
    if len(content) > MAX_SIMPLE_UPLOAD:
        raise DropboxError("That file is too large to send to Dropbox.")
    path = f"{folder.rstrip('/')}/{filename}"
    arg = {"path": path, "mode": "add", "autorename": True, "mute": False}
    try:
        response = await client.post(
            UPLOAD_URL,
            content=content,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/octet-stream",
                # Dropbox requires non-ASCII characters in this header to be \\u-escaped.
                "Dropbox-API-Arg": json.dumps(arg, ensure_ascii=True),
            },
            timeout=httpx.Timeout(120.0, connect=10.0),
        )
    except httpx.HTTPError:
        raise DropboxError("Couldn't reach Dropbox. Try again in a moment.") from None
    if response.status_code != 200:
        logger.warning("Dropbox upload failed: %s %r", response.status_code, response.text[:500])
    if response.status_code == 401:
        raise DropboxAuthError("Your Dropbox link has expired. Please reconnect.")
    if response.status_code == 400 and "required scope" in response.text:
        raise DropboxError(
            "Home Library's Dropbox app isn't allowed to save files. Turn on files.content.write "
            "in the Dropbox App Console, then disconnect and reconnect your Dropbox."
        )
    if response.status_code == 409 and "insufficient_space" in response.text:
        raise DropboxError("Your Dropbox is full.")
    if response.status_code != 200:
        raise DropboxError("Dropbox couldn't save the file. Check the folder in your settings.")
    try:
        return str(_json(response).get("path_display") or path)
    except DropboxError:
        return path  # the upload itself succeeded
