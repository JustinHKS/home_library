"""Creating and changing users. Shared by the CLI and the invite sign-up page."""

import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import MIN_PASSWORD_LENGTH, hash_password, normalize_username
from app.errors import UserError
from app.models import User

USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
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


def set_email(db: Session, target: User, email: str) -> None:
    """The address this person signs in to Cloudflare with. Empty removes it."""
    email = email.strip().lower()
    if email and (len(email) > 254 or not EMAIL_PATTERN.fullmatch(email)):
        raise UserError("That doesn't look like an email address.")
    target.email = email or None
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise UserError("Someone else already has that email address.") from None


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email.strip().lower()))


def list_users_with_counts(db: Session) -> list[tuple[User, int]]:
    """All users (admins first, then by name) with how many books each added."""
    from sqlalchemy import func

    from app.models import Book

    rows = db.execute(
        select(User, func.count(Book.id))
        .outerjoin(Book, Book.added_by_id == User.id)
        .group_by(User.id)
        .order_by(User.is_admin.desc(), User.username)
    )
    return [(user, count) for user, count in rows]


def _admin_count(db: Session) -> int:
    from sqlalchemy import func

    return db.scalar(select(func.count(User.id)).where(User.is_admin.is_(True))) or 0


def set_admin(db: Session, actor: User, target: User, is_admin: bool) -> None:
    """Grant or remove admin. You can't change your own role (no accidental lock-out), and
    there must always be at least one admin."""
    if target.id == actor.id:
        raise UserError("You can't change your own admin status. Ask another admin.")
    if not is_admin and target.is_admin and _admin_count(db) <= 1:
        raise UserError("There must be at least one admin.")
    target.is_admin = is_admin
    db.commit()


def delete_user(db: Session, actor: User, target: User) -> None:
    """Remove an account. Their books stay (added_by becomes empty); their reading notes go."""
    if target.id == actor.id:
        raise UserError("You can't delete your own account here.")
    if target.is_admin and _admin_count(db) <= 1:
        raise UserError("There must be at least one admin.")
    db.delete(target)
    db.commit()
