"""Admin commands. Users made here are admins; everyone else joins through an invite link.

python -m app.cli create-user alice
python -m app.cli set-password alice
python -m app.cli list-users
python -m app.cli delete-user alice
python -m app.cli seed-genres
"""

import argparse
import getpass
import sys
from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import make_engine, make_sessionmaker
from app.errors import UserError
from app.models import User
from app.services.genres import seed_default_genres
from app.services.users import create_user, get_user, set_password


def prompt_new_password() -> str:
    password = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != password:
        raise UserError("Passwords don't match.")
    return password


def delete_user(db: Session, username: str) -> None:
    user = get_user(db, username)
    if user is None:
        raise UserError(f"No user named '{username.strip().lower()}'.")
    db.delete(user)
    db.commit()


def list_users(db: Session) -> list[str]:
    users = db.scalars(select(User).order_by(User.username))
    return [f"{u.username}{' (admin)' if u.is_admin else ''}" for u in users]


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
    sub.add_parser("seed-genres")
    args = parser.parse_args(argv)

    if session_factory is None:
        session_factory = make_sessionmaker(make_engine(get_settings()))

    try:
        with session_factory() as db:
            if args.command == "create-user":
                user = create_user(db, args.username, password_prompt(), is_admin=True)
                print(f"Created admin user '{user.username}'.")
            elif args.command == "set-password":
                set_password(db, args.username, password_prompt())
                print(f"Password updated for '{args.username.strip().lower()}'.")
            elif args.command == "delete-user":
                delete_user(db, args.username)
                print(f"Deleted user '{args.username.strip().lower()}'.")
            elif args.command == "list-users":
                print("\n".join(list_users(db)) or "(no users)")
            elif args.command == "seed-genres":
                print(f"Added {seed_default_genres(db)} starter genres.")
    except UserError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
