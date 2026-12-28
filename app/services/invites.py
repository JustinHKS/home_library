"""Invitation links: an admin creates one, the invitee opens it and picks a username/password."""

import hashlib
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.errors import UserError
from app.models import Invitation, User, utcnow
from app.services.users import create_user

DEFAULT_EXPIRY_DAYS = 7
MAX_EXPIRY_DAYS = 30


class InviteError(Exception):
    """The invite link can't be used (unknown, expired, revoked or already used)."""


def hash_token(token: str) -> str:
    # The token is 256 random bits, so a fast hash is enough (unlike passwords, it can't be
    # guessed from a dictionary).
    return hashlib.sha256(token.encode()).hexdigest()


def create_invite(
    db: Session, created_by: User, label: str = "", days: int = DEFAULT_EXPIRY_DAYS
) -> tuple[Invitation, str]:
    """Create an invitation. Returns it with the plain token, which is never stored."""
    if not 1 <= days <= MAX_EXPIRY_DAYS:
        raise UserError(f"Expiry must be between 1 and {MAX_EXPIRY_DAYS} days.")
    token = secrets.token_urlsafe(32)
    invite = Invitation(
        token_hash=hash_token(token),
        label=label.strip()[:100],
        created_by=created_by,
        expires_at=utcnow() + timedelta(days=days),
    )
    db.add(invite)
    db.commit()
    return invite, token


def find_usable(db: Session, token: str, now: datetime | None = None) -> Invitation | None:
    invite = db.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token)))
    if invite is None or invite.status(now) != "pending":
        return None
    return invite


def accept_invite(
    db: Session, token: str, username: str, password: str, *, email: str | None = None
) -> User:
    """Create the invitee's account and mark the invite used, in one transaction.

    The UPDATE ... WHERE used_at IS NULL claims the invite atomically, so two people opening
    the same link at once can't both create an account.
    """
    now = utcnow()
    if find_usable(db, token, now) is None:
        raise InviteError("This invite link is invalid, expired or already used.")
    user = create_user(db, username, password, commit=False)  # may raise UserError
    user.email = email.strip().lower() if email else None  # verified by Cloudflare
    claimed = db.execute(
        update(Invitation)
        .where(
            Invitation.token_hash == hash_token(token),
            Invitation.used_at.is_(None),
            Invitation.revoked_at.is_(None),
            Invitation.expires_at > now,
        )
        .values(used_at=now, used_by_id=user.id)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        db.rollback()
        raise InviteError("This invite link is invalid, expired or already used.")
    db.commit()
    return user


def revoke_invite(db: Session, invite_id: int) -> None:
    invite = db.get(Invitation, invite_id)
    if invite is not None and invite.status() == "pending":
        invite.revoked_at = utcnow()
        db.commit()


def list_invites(db: Session) -> list[Invitation]:
    return list(db.scalars(select(Invitation).order_by(Invitation.created_at.desc())))
