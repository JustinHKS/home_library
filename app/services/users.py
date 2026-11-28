"""Creating and changing users. Shared by the CLI and the invite sign-up page."""

import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import MIN_PASSWORD_LENGTH, hash_password, normalize_username
from app.errors import UserError
from app.models import User

USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
USERNAME_RULES = "2 to 32 characters: letters, numbers, dot, dash or underscore"


def validate_username(username: str) -> str:
    username = normalize_username(username)
    if not USERNAME_PATTERN.fullmatch(username):
        raise UserError(f"Username must be {USERNAME_RULES}.")
    return username


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise UserError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")


def get_user(db: Session, username: str) -> User | None:
    return db.scalar(select(User).where(User.username == normalize_username(username)))


def create_user(
    db: Session, username: str, password: str, *, is_admin: bool = False, commit: bool = True
) -> User:
    username = validate_username(username)
    validate_password(password)
    if get_user(db, username):
        raise UserError(f"The username '{username}' is taken.")
    user = User(username=username, password_hash=hash_password(password), is_admin=is_admin)
    db.add(user)
    try:
        if commit:
            db.commit()
        else:
            db.flush()  # assigns user.id without ending the caller's transaction
    except IntegrityError:
        # Someone else took the name between the check above and this insert.
        db.rollback()
        raise UserError(f"The username '{username}' is taken.") from None
    return user


def set_password(db: Session, username: str, password: str) -> None:
    user = get_user(db, username)
    if user is None:
        raise UserError(f"No user named '{normalize_username(username)}'.")
    validate_password(password)
    user.password_hash = hash_password(password)
    db.commit()
