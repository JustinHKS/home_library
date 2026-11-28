"""Authentication: password hashing, sessions, CSRF protection and login rate limiting."""

import hashlib
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Annotated
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User

_hasher = PasswordHasher()
# Verified against when the username doesn't exist, so response time doesn't reveal valid names.
_DUMMY_HASH = _hasher.hash("not-a-real-password")

MIN_PASSWORD_LENGTH = 8
SESSION_USER_KEY = "user_id"
SESSION_AUTH_KEY = "auth"
SESSION_CSRF_KEY = "csrf_token"
CSRF_FORM_FIELD = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"


# --- Passwords ---------------------------------------------------------------------------


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def normalize_username(username: str) -> str:
    """Usernames are case-insensitive: stored and compared lowercase."""
    return username.strip().lower()


def authenticate(db: Session, username: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.username == normalize_username(username)))
    if user is None:
        verify_password(_DUMMY_HASH, password)
        return None
    if not verify_password(user.password_hash, password):
        return None
    if _hasher.check_needs_rehash(user.password_hash):  # argon2 parameters were upgraded
        user.password_hash = hash_password(password)
        db.commit()
    return user


# --- Sessions ----------------------------------------------------------------------------


class LoginRequiredError(Exception):
    """Raised by `require_user`; turned into a redirect to /login by an exception handler."""

    def __init__(self, next_path: str) -> None:
        self.next_path = next_path


def _auth_fingerprint(user: User) -> str:
    """Short digest of the password hash. Sessions are signed cookies the server can't revoke,
    so storing this means changing a password logs out every existing session."""
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


def log_in(request: Request, user: User) -> None:
    request.session.clear()  # drop anything set before login (incl. the old CSRF token)
    request.session[SESSION_USER_KEY] = user.id
    request.session[SESSION_AUTH_KEY] = _auth_fingerprint(user)


def log_out(request: Request) -> None:
    request.session.clear()


def _return_path(request: Request) -> str:
    """Where to send the user after logging in: the page they were on, query string included.

    For htmx requests the request URL is a fragment endpoint, so use the page htmx reports.
    """
    url = request.url
    current = request.headers.get("HX-Current-URL") if request.headers.get("HX-Request") else None
    if current:
        parsed = urlsplit(current)
        if parsed.path:
            return parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return url.path + (f"?{url.query}" if url.query else "")


def require_user(request: Request, db: Annotated[Session, Depends(get_db)]) -> User:
    user_id = request.session.get(SESSION_USER_KEY)
    user = db.get(User, user_id) if isinstance(user_id, int) else None
    if user is None or request.session.get(SESSION_AUTH_KEY) != _auth_fingerprint(user):
        request.session.clear()
        raise LoginRequiredError(next_path=_return_path(request))
    request.state.user = user
    return user


CurrentUser = Annotated[User, Depends(require_user)]


def require_admin(user: CurrentUser) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can do this")
    return user


AdminUser = Annotated[User, Depends(require_admin)]


def safe_next(next_path: str | None) -> str:
    """Only allow redirects to local paths, so /login?next=https://evil.example can't be abused."""
    if next_path and next_path.startswith("/") and not next_path.startswith("//"):
        return next_path
    return "/"


# --- CSRF --------------------------------------------------------------------------------


def csrf_token(request: Request) -> str:
    """Return this session's CSRF token, creating it on first use."""
    token = request.session.get(SESSION_CSRF_KEY)
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session[SESSION_CSRF_KEY] = token
    return token


async def verify_csrf(request: Request) -> None:
    """Reject state-changing requests that don't echo the session's CSRF token.

    Forms send it as a hidden field; htmx sends it as a header (set once in base.html).
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    expected = request.session.get(SESSION_CSRF_KEY)
    sent = request.headers.get(CSRF_HEADER)
    if sent is None:
        form = await request.form()
        field = form.get(CSRF_FORM_FIELD)
        sent = field if isinstance(field, str) else None
    if not expected or not sent or not secrets.compare_digest(expected, sent):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Invalid or missing CSRF token")


# --- Rate limiting -----------------------------------------------------------------------


class LoginRateLimiter:
    """Allow at most `max_attempts` login attempts per username within `window_seconds`.

    Keyed by username, not IP: behind Docker and the Cloudflare tunnel every request arrives
    from the same proxy address, so an IP key would let one person's typos lock out everyone.

    An attempt is counted *before* the password is checked (`try_acquire`), under a lock, so
    parallel requests can't sneak extra guesses in. A successful login clears that username.
    In memory, so it resets on restart. That's fine for a single-process home app.
    """

    def __init__(
        self,
        max_attempts: int = 5,
        window_seconds: float = 15 * 60,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 10_000,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._clock = clock
        self._attempts: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str) -> deque[float]:
        attempts = self._attempts.get(key)
        if attempts is None:
            return deque()
        cutoff = self._clock() - self.window_seconds
        while attempts and attempts[0] < cutoff:
            attempts.popleft()
        if not attempts:  # don't keep an entry for every name ever tried
            del self._attempts[key]
        return attempts

    def try_acquire(self, key: str) -> bool:
        """Record an attempt and return True, or return False if the key is blocked."""
        with self._lock:
            if len(self._prune(key)) >= self.max_attempts:
                return False
            if key not in self._attempts and len(self._attempts) >= self.max_keys:
                self._attempts.pop(next(iter(self._attempts)))  # evict the oldest key
            self._attempts.setdefault(key, deque()).append(self._clock())
            return True

    def refund(self, key: str) -> None:
        """Forget the most recent attempt (a successful login), keeping earlier failures."""
        with self._lock:
            attempts = self._attempts.get(key)
            if attempts:
                attempts.pop()
                if not attempts:
                    del self._attempts[key]

    def reset(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)
