import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.errors import UserError
from app.models import User
from app.services import users
from tests.conftest import get_csrf, login


def test_users_page_lists_everyone(auth_client: TestClient, member: User) -> None:
    page = auth_client.get("/admin/users")
    assert page.status_code == 200
    assert "alice" in page.text and "bob" in page.text and "(you)" in page.text


def test_make_and_remove_admin(auth_client: TestClient, db: Session, member: User) -> None:
    token = get_csrf(auth_client, "/admin/users")
    auth_client.post(f"/admin/users/{member.id}/admin", data={"csrf_token": token})
    db.refresh(member)
    assert member.is_admin
    auth_client.post(f"/admin/users/{member.id}/member", data={"csrf_token": token})
    db.refresh(member)
    assert not member.is_admin


def test_cannot_change_own_role(auth_client: TestClient, user: User, db: Session) -> None:
    token = get_csrf(auth_client, "/admin/users")
    page = auth_client.post(f"/admin/users/{user.id}/member", data={"csrf_token": token})
    assert "can&#39;t change your own" in page.text or "change your own admin" in page.text
    db.refresh(user)
    assert user.is_admin


def test_last_admin_is_protected(db: Session, user: User, member: User) -> None:
    other_admin = users.create_user(db, "carol", "long-enough", is_admin=True)
    users.set_admin(db, other_admin, user, False)  # fine: carol remains
    with pytest.raises(UserError, match="at least one admin"):
        users.set_admin(db, member, other_admin, False)  # would leave no admins


def test_delete_user_keeps_their_books(auth_client: TestClient, db: Session, member: User) -> None:
    from app.models import Book

    db.add(Book(title="Dune", added_by=member))
    db.commit()
    token = get_csrf(auth_client, "/admin/users")
    member_id = member.id
    auth_client.post(f"/admin/users/{member_id}/delete", data={"csrf_token": token})
    db.expire_all()
    assert db.get(User, member_id) is None
    assert db.query(Book).one().added_by_id is None


def test_members_cannot_manage_users(client: TestClient, member: User, user: User) -> None:
    login(client, "bob")
    assert client.get("/admin/users").status_code == 403
    token = get_csrf(client, "/")
    assert (
        client.post(f"/admin/users/{member.id}/admin", data={"csrf_token": token}).status_code
        == 403
    )
