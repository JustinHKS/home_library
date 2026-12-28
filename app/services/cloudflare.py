"""Sign in with Cloudflare Access (OpenID Connect: authorization code + PKCE).

It only opens accounts that an admin gave an email address (see services/users.py). The ID token
comes straight from Cloudflare over HTTPS in exchange for our client secret, so its claims are
checked but its signature doesn't need to be (OpenID Connect Core 3.1.3.7, rule 6).
"""

import base64
import json
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from app.errors import UserError
from app.services.dropbox import Pkce


class CloudflareError(UserError):
    """The sign-in didn't work (message is safe to show)."""


def authorize_url(
    issuer: str, client_id: str, redirect_uri: str, state: str, nonce: str, pkce: Pkce
) -> str:
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": pkce.challenge,
        "code_challenge_method": "S256",
    }
    return f"{issuer}/authorization?{urlencode(params)}"


def _claims(id_token: str) -> dict[str, Any]:
    payload = id_token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if not isinstance(claims, dict):
        raise ValueError("not an object")
    return claims


async def signed_in_email(
    client: httpx.AsyncClient,
    issuer: str,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    verifier: str,
    nonce: str,
) -> str:
    """Trade the code for the email address Cloudflare vouches for."""
    failed = CloudflareError("Cloudflare sign-in didn't work. Try again, or use your password.")
    try:
        response = await client.post(
            f"{issuer}/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": verifier,
            },
        )
        response.raise_for_status()
        claims = _claims(response.json()["id_token"])
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise failed from None
    audience = claims.get("aud")
    expires = claims.get("exp")
    email = claims.get("email")
    if (
        claims.get("iss") != issuer
        or client_id not in (audience if isinstance(audience, list) else [audience])
        or not isinstance(expires, int | float)
        or expires < time.time()
        or claims.get("nonce") != nonce
        or not isinstance(email, str)
        or not email
    ):
        raise failed
    return email
