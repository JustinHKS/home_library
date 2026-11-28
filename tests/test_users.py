import pytest
from sqlalchemy.orm import Session

from app.auth import authenticate, verify_password
from app.errors import UserError
from app.models import User
from app.services.users import create_user, set_password, validate_username
from tests.conftest import TEST_PASSWORD


@pytest.mark.parametrize(
    ("raw", "expected"), [("Alice", "alice"), ("  bob.smith ", "bob.smith"), ("a_1-b", "a_1-b")]
)
def test_valid_usernames_are_normalized(raw: str, expected: str) -> None:
    assert validate_username(raw) == expected


@pytest.mark.parametrize("raw", ["", "a", "has space", "émile", "-starts-with-dash", "x" * 33])
def test_invalid_usernames(raw: str) -> None:
    with pytest.raises(UserError):
        validate_username(raw)


def test_usernames_are_case_insensitive(db: Session, user: User) -> None:
    with pytest.raises(UserError, match="taken"):
        create_user(db, "ALICE", "long-enough")
    assert authenticate(db, " Alice ", TEST_PASSWORD) == user


def test_short_password_rejected(db: Session) -> None:
    with pytest.raises(UserError, match="at least 8"):
        create_user(db, "carol", "short")


def test_set_password(db: Session, user: User) -> None:
    set_password(db, "ALICE", "a-new-password")
    db.refresh(user)
    assert verify_password(user.password_hash, "a-new-password")


def test_set_password_unknown_user(db: Session) -> None:
    with pytest.raises(UserError, match="No user"):
        set_password(db, "ghost", "long-enough")


def test_username_race_becomes_friendly_error(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate losing a race: the pre-check sees no user, but the insert hits UNIQUE."""
    from app.services import users

    create_user(db, "sam", "long-enough")
    monkeypatch.setattr(users, "get_user", lambda *_: None)
    with pytest.raises(UserError, match="taken"):
        create_user(db, "sam", "long-enough")
