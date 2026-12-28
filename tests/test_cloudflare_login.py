import base64
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import User
from app.services import invites, users
from tests.conftest import TEST_PASSWORD, get_csrf

ISSUER = "https://team.cloudflareaccess.com/cdn-cgi/access/sso/oidc/abc"


@pytest.fixture
def cloudflare_app(app: FastAPI) -> FastAPI:
    app.state.settings.cloudflare_login_issuer = ISSUER
    app.state.settings.cloudflare_login_client_id = "abc"
    app.state.settings.cloudflare_login_client_secret = "shh"
    return app


def id_token(**claims: object) -> str:
    def part(data: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256'})}.{part(claims)}.signature"


def sign_in(client: TestClient, next_path: str = "/library", **changes: object) -> tuple[int, str]:
    """Go through Cloudflare. Returns the final status and the redirect target or page."""
    start = client.get(
        "/login/cloudflare", params={"next": next_path}, follow_redirects=False
    ).headers["location"]
    assert start.startswith(f"{ISSUER}/authorization?")
    sent = {k: v[0] for k, v in parse_qs(urlsplit(start).query).items()}
    claims = {
        "iss": ISSUER,
        "aud": ["abc"],
        "exp": time.time() + 60,
        "nonce": sent["nonce"],
        "email": "Bob@Example.com",
        **changes,
    }
    state = str(claims.pop("state", sent["state"]))
    with respx.mock:
        respx.post(f"{ISSUER}/token").respond(json={"id_token": id_token(**claims)})
        done = client.get(
            "/login/cloudflare/callback",
            params={"code": "c", "state": state},
            follow_redirects=False,
        )
    return done.status_code, done.headers.get("location") or done.text


def test_hidden_until_set_up(client: TestClient) -> None:
    assert "Cloudflare" not in client.get("/login").text
    assert client.get("/login/cloudflare").status_code == 404


def test_opens_the_account_with_that_email(
    cloudflare_app: FastAPI, client: TestClient, db: Session, member: User
) -> None:
    assert "Continue with Cloudflare" in client.get("/login").text
    code, text = sign_in(client)
    assert code == 403 and "No account here uses" in text
    assert client.get("/library", follow_redirects=False).status_code == 303

    users.set_email(db, member, " BOB@example.com ")
    assert sign_in(client) == (303, "/library")
    assert "bob" in client.get("/more").text
    client.cookies.clear()
    assert sign_in(client, next_path="https://evil.example") == (303, "/")


@pytest.mark.parametrize(
    "bad",
    [
        {"iss": "https://other.example"},
        {"aud": ["other"]},
        {"exp": 1},
        {"exp": None},
        {"nonce": "old"},
        {"email": None},
        {"state": "forged"},
    ],
)
def test_bad_answers_are_refused(
    cloudflare_app: FastAPI,
    client: TestClient,
    db: Session,
    member: User,
    bad: dict[str, Any],
) -> None:
    users.set_email(db, member, "bob@example.com")
    assert sign_in(client, **bad)[0] == 400
    assert client.get("/library", follow_redirects=False).status_code == 303


def test_admin_sets_emails(
    cloudflare_app: FastAPI, auth_client: TestClient, db: Session, user: User, member: User
) -> None:
    token = get_csrf(auth_client, "/admin/users")

    def save(target: User, email: str) -> str:
        return auth_client.post(
            f"/admin/users/{target.id}/email", data={"csrf_token": token, "email": email}
        ).text

    save(member, "Bob@example.com")
    db.refresh(member)
    assert member.email == "bob@example.com"
    assert "already has that email" in save(user, "bob@example.com")
    assert "look like an email" in save(user, "nonsense")
    save(member, "")
    db.refresh(member)
    assert member.email is None


def test_members_cannot_set_emails(
    cloudflare_app: FastAPI, client: TestClient, db: Session, member: User
) -> None:
    users.set_email(db, member, "bob@example.com")
    sign_in(client)
    token = get_csrf(client, "/more")
    reply = client.post(
        f"/admin/users/{member.id}/email", data={"csrf_token": token, "email": "x@example.com"}
    )
    assert reply.status_code == 403


def password_login(client: TestClient, username: str) -> int:
    page = "/login?password=1"
    data = {"username": username, "password": TEST_PASSWORD, "csrf_token": get_csrf(client, page)}
    return client.post("/login", data=data, follow_redirects=False).status_code


def test_only_admins_can_still_use_a_password(
    cloudflare_app: FastAPI, client: TestClient, user: User, member: User
) -> None:
    assert 'type="password"' not in client.get("/login").text
    assert password_login(client, "bob") == 401
    assert password_login(client, "alice") == 303


def test_joining_with_an_invite(
    cloudflare_app: FastAPI, client: TestClient, db: Session, user: User
) -> None:
    _, token = invites.create_invite(db, user)
    path = f"/invite/{token}"
    page = client.get(path).text
    assert 'type="password"' not in page

    def choose(username: str) -> str:
        data = {"username": username, "csrf_token": get_csrf(client, path)}
        return client.post(path, data=data).text

    assert "is taken" in choose("alice")
    assert "Continue with Cloudflare" in choose("Carol")
    assert users.get_user(db, "carol") is None  # not until Cloudflare says who it is
    assert sign_in(client, email="Carol@example.com") == (303, "/library")
    carol = users.get_user(db, "carol")
    assert carol is not None and carol.email == "carol@example.com" and not carol.is_admin
    assert client.get(path).status_code == 410  # used up

    # Without a new invite, someone unknown is still refused.
    client.cookies.clear()
    assert sign_in(client, email="dave@example.com")[0] == 403


def test_a_revoked_invite_makes_no_account(
    cloudflare_app: FastAPI, client: TestClient, db: Session, user: User
) -> None:
    invite, token = invites.create_invite(db, user)
    path = f"/invite/{token}"
    client.post(path, data={"username": "carol", "csrf_token": get_csrf(client, path)})
    invites.revoke_invite(db, invite.id)
    assert sign_in(client, email="carol@example.com")[0] == 400
    assert users.get_user(db, "carol") is None
