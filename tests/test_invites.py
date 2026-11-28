import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.errors import UserError
from app.models import Invitation, User, utcnow
from app.services import invites
from app.services.users import get_user
from tests.conftest import get_csrf, login

# --- Service --------------------------------------------------------------------------------


def test_token_is_stored_hashed(db: Session, user: User) -> None:
    invite, token = invites.create_invite(db, user, "Mum")
    assert token not in invite.token_hash
    assert invite.token_hash == invites.hash_token(token)
    assert invite.status() == "pending"
    assert invite.expires_at.tzinfo is not None  # UTCDateTime returns aware values


def test_accept_creates_member_and_uses_invite(db: Session, user: User) -> None:
    invite, token = invites.create_invite(db, user)
    new_user = invites.accept_invite(db, token, "Carol", "long-enough")
    assert new_user.username == "carol"
    assert not new_user.is_admin
    db.refresh(invite)
    assert invite.status() == "used"
    assert invite.used_by_id == new_user.id


def test_invite_is_single_use(db: Session, user: User) -> None:
    _, token = invites.create_invite(db, user)
    invites.accept_invite(db, token, "carol", "long-enough")
    with pytest.raises(invites.InviteError):
        invites.accept_invite(db, token, "dave", "long-enough")
    assert get_user(db, "dave") is None


def test_expired_invite_rejected(db: Session, user: User) -> None:
    invite, token = invites.create_invite(db, user)
    invite.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert invites.find_usable(db, token) is None
    with pytest.raises(invites.InviteError):
        invites.accept_invite(db, token, "carol", "long-enough")


def test_revoked_invite_rejected(db: Session, user: User) -> None:
    invite, token = invites.create_invite(db, user)
    invites.revoke_invite(db, invite.id)
    with pytest.raises(invites.InviteError):
        invites.accept_invite(db, token, "carol", "long-enough")


def test_bad_username_leaves_invite_usable(db: Session, user: User) -> None:
    _, token = invites.create_invite(db, user)
    with pytest.raises(UserError):
        invites.accept_invite(db, token, "alice", "long-enough")  # taken
    db.rollback()
    assert invites.find_usable(db, token) is not None


def test_unknown_token(db: Session) -> None:
    assert invites.find_usable(db, "not-a-real-token") is None


@pytest.mark.parametrize("days", [0, 31])
def test_expiry_bounds(db: Session, user: User, days: int) -> None:
    with pytest.raises(UserError):
        invites.create_invite(db, user, days=days)


# --- Web --------------------------------------------------------------------------------------


def _create_link(client: TestClient, label: str = "Mum") -> str:
    token = get_csrf(client, "/admin/invites")
    response = client.post("/admin/invites", data={"label": label, "days": 7, "csrf_token": token})
    assert response.status_code == 200
    match = re.search(r'id="invite-link" value="([^"]+)"', response.text)
    assert match
    return match.group(1)


def test_admin_creates_link(auth_client: TestClient) -> None:
    link = _create_link(auth_client)
    assert link.startswith("http://testserver/invite/")
    page = auth_client.get("/admin/invites").text
    assert "Mum" in page
    assert link not in page  # shown once, never again


def test_link_uses_public_base_url(auth_client: TestClient, app: object) -> None:
    auth_client.app.state.settings.public_base_url = "https://books.example.com/"  # type: ignore[attr-defined]
    assert _create_link(auth_client).startswith("https://books.example.com/invite/")


def test_member_cannot_manage_invites(client: TestClient, member: User) -> None:
    login(client, "bob")
    assert client.get("/admin/invites").status_code == 403
    token = get_csrf(client, "/")
    response = client.post("/admin/invites", data={"csrf_token": token})
    assert response.status_code == 403


def test_invite_link_hidden_from_members_nav(client: TestClient, member: User) -> None:
    login(client, "bob")
    assert "/admin/invites" not in client.get("/").text


def test_anonymous_redirected_from_admin(client: TestClient) -> None:
    response = client.get("/admin/invites", follow_redirects=False)
    assert response.status_code == 303


def test_full_signup_flow(auth_client: TestClient, app: object) -> None:
    link = _create_link(auth_client)
    path = link.removeprefix("http://testserver")
    auth_client.cookies.clear()  # the invitee is a different browser

    form = auth_client.get(path)
    assert form.status_code == 200
    token = get_csrf(auth_client, path)
    response = auth_client.post(
        path,
        data={
            "username": "Carol",
            "password": "long-enough",
            "password_confirm": "long-enough",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    home = auth_client.get("/")
    assert home.status_code == 200
    assert 'class="tabbar"' in home.text
    assert auth_client.get(path).status_code == 410  # link is spent


def test_signup_password_mismatch(client: TestClient, db: Session, user: User) -> None:
    _, token = invites.create_invite(db, user)
    path = f"/invite/{token}"
    csrf = get_csrf(client, path)
    response = client.post(
        path,
        data={
            "username": "carol",
            "password": "long-enough",
            "password_confirm": "different!",
            "csrf_token": csrf,
        },
    )
    assert response.status_code == 400
    assert "match" in response.text  # "don't" is HTML-escaped
    assert invites.find_usable(db, token) is not None


def test_signup_requires_csrf(client: TestClient, db: Session, user: User) -> None:
    _, token = invites.create_invite(db, user)
    client.get(f"/invite/{token}")
    response = client.post(
        f"/invite/{token}",
        data={"username": "carol", "password": "long-enough", "password_confirm": "long-enough"},
    )
    assert response.status_code == 403


def test_invalid_link_page(client: TestClient) -> None:
    response = client.get("/invite/nonsense")
    assert response.status_code == 410
    assert "can't be used" in response.text


def test_admin_revokes(auth_client: TestClient, db: Session) -> None:
    _create_link(auth_client)
    invite = db.query(Invitation).one()
    token = get_csrf(auth_client, "/admin/invites")
    auth_client.post(f"/admin/invites/{invite.id}/revoke", data={"csrf_token": token})
    db.refresh(invite)
    assert invite.status() == "revoked"
