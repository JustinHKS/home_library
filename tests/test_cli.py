import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from app.cli import list_users, main
from app.services.users import get_user


def test_create_user_makes_admin(
    app: FastAPI, db: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["create-user", "Carol"],
        session_factory=app.state.sessionmaker,
        password_prompt=lambda: "long-enough",
    )
    assert code == 0
    assert "Created admin user 'carol'" in capsys.readouterr().out
    carol = get_user(db, "carol")
    assert carol is not None and carol.is_admin


def test_list_users_marks_admins(db: Session) -> None:
    from app.services.users import create_user

    create_user(db, "zoe", "long-enough")
    create_user(db, "amy", "long-enough", is_admin=True)
    assert list_users(db) == ["amy (admin)", "zoe"]


def test_set_password_and_delete(app: FastAPI, capsys: pytest.CaptureFixture[str]) -> None:
    factory = app.state.sessionmaker
    main(["create-user", "dan"], session_factory=factory, password_prompt=lambda: "long-enough")
    assert main(["set-password", " DAN "], factory, password_prompt=lambda: "new-password") == 0
    assert main(["delete-user", "dan"], session_factory=factory) == 0
    assert "Deleted user 'dan'" in capsys.readouterr().out


def test_main_reports_errors(app: FastAPI, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["delete-user", "ghost"], session_factory=app.state.sessionmaker)
    assert code == 1
    assert "No user named 'ghost'" in capsys.readouterr().err


def test_main_rejects_short_password(app: FastAPI, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["create-user", "eve"], session_factory=app.state.sessionmaker, password_prompt=lambda: "x"
    )
    assert code == 1
    assert "at least 8" in capsys.readouterr().err
