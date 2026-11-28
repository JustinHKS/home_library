"""Admin commands. There is no sign-up page, so users are managed from the command line.

python -m app.cli create-user alice
python -m app.cli set-password alice
python -m app.cli list-users
python -m app.cli delete-user alice
"""

import argparse
import getpass
import sys
from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import MIN_PASSWORD_LENGTH, hash_password
from app.config import get_settings
from app.db import make_engine, make_sessionmaker
from app.models import User


class CliError(Exception):
    pass


def prompt_new_password() -> str:
    password = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != password:
        raise CliError("Passwords don't match.")
    return password


def _validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise CliError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")


def _get_user(db: Session, username: str) -> User:
    username = username.strip()  # match create-user and login, which strip too
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        raise CliError(f"No user named '{username}'.")
    return user


def create_user(db: Session, username: str, password: str) -> User:
    username = username.strip()
    if not username:
        raise CliError("Username can't be empty.")
    if db.scalar(select(User).where(User.username == username)):
        raise CliError(f"User '{username}' already exists.")
    _validate_password(password)
    user = User(username=username, password_hash=hash_password(password))
    db.add(user)
    db.commit()
    return user


def set_password(db: Session, username: str, password: str) -> None:
    user = _get_user(db, username)
    _validate_password(password)
    user.password_hash = hash_password(password)
    db.commit()


def delete_user(db: Session, username: str) -> None:
    db.delete(_get_user(db, username))
    db.commit()


def list_users(db: Session) -> list[str]:
    return list(db.scalars(select(User.username).order_by(User.username)))


def main(
    argv: Sequence[str] | None = None,
    session_factory: Callable[[], Session] | None = None,
    password_prompt: Callable[[], str] = prompt_new_password,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create-user", "set-password", "delete-user"):
        sub.add_parser(name).add_argument("username")
    sub.add_parser("list-users")
    args = parser.parse_args(argv)

    if session_factory is None:
        session_factory = make_sessionmaker(make_engine(get_settings()))

    try:
        with session_factory() as db:
            if args.command == "create-user":
                create_user(db, args.username, password_prompt())
                print(f"Created user '{args.username.strip()}'.")
            elif args.command == "set-password":
                set_password(db, args.username, password_prompt())
                print(f"Password updated for '{args.username}'.")
            elif args.command == "delete-user":
                delete_user(db, args.username)
                print(f"Deleted user '{args.username}'.")
            elif args.command == "list-users":
                print("\n".join(list_users(db)) or "(no users)")
    except CliError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
