import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from app.auth import verify_password
from app.cli import CliError, create_user, list_users, main, set_password
from app.models import User


def test_create_and_list_users(db: Session) -> None:
    create_user(db, "  bob ", "long-enough")
    create_user(db, "alice", "long-enough")
    assert list_users(db) == ["alice", "bob"]


def test_create_user_rejects_duplicate(db: Session) -> None:
    create_user(db, "alice", "long-enough")
    with pytest.raises(CliError, match="already exists"):
        create_user(db, "alice", "long-enough")


@pytest.mark.parametrize(("username", "password"), [("", "long-enough"), ("bob", "short")])
def test_create_user_validates(db: Session, username: str, password: str) -> None:
    with pytest.raises(CliError):
        create_user(db, username, password)


def test_set_password(db: Session, user: User) -> None:
    set_password(db, "alice", "a-new-password")
    db.refresh(user)
    assert verify_password(user.password_hash, "a-new-password")


def test_main_create_user(app: FastAPI, db: Session, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["create-user", "carol"],
        session_factory=app.state.sessionmaker,
        password_prompt=lambda: "long-enough",
    )
    assert code == 0
    assert "Created user 'carol'" in capsys.readouterr().out
    assert list_users(db) == ["carol"]


def test_main_reports_errors(app: FastAPI, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["delete-user", "ghost"], session_factory=app.state.sessionmaker)
    assert code == 1
    assert "No user named 'ghost'" in capsys.readouterr().err
