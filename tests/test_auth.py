from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth import LoginRateLimiter, authenticate, hash_password, safe_next, verify_password
from app.models import User
from app.services.users import create_user, set_password
from tests.conftest import TEST_PASSWORD, get_csrf, login

# --- Unit: passwords, redirects, rate limiter ---------------------------------------------


def test_password_hash_roundtrip() -> None:
    hashed = hash_password("s3cret-password")
    assert hashed != "s3cret-password"
    assert verify_password(hashed, "s3cret-password")
    assert not verify_password(hashed, "wrong-password")


def test_verify_password_handles_garbage_hash() -> None:
    assert not verify_password("not-an-argon2-hash", "anything")


def test_authenticate(db: Session, user: User) -> None:
    assert authenticate(db, "alice", TEST_PASSWORD) == user
    assert authenticate(db, "alice", "wrong") is None
    assert authenticate(db, "nobody", TEST_PASSWORD) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/books?page=2", "/books?page=2"),
        (None, "/"),
        ("", "/"),
        ("https://evil.example", "/"),
        ("//evil.example", "/"),
        ("javascript:alert(1)", "/"),
    ],
)
def test_safe_next(raw: str | None, expected: str) -> None:
    assert safe_next(raw) == expected


def test_rate_limiter_blocks_then_expires() -> None:
    now = [0.0]
    limiter = LoginRateLimiter(max_attempts=3, window_seconds=60, clock=lambda: now[0])
    assert all(limiter.try_acquire("alice") for _ in range(3))
    assert not limiter.try_acquire("alice")
    assert limiter.try_acquire("bob")  # other users unaffected
    now[0] = 61
    assert limiter.try_acquire("alice")


def test_rate_limiter_reset() -> None:
    limiter = LoginRateLimiter(max_attempts=1)
    assert limiter.try_acquire("alice")
    limiter.reset("alice")
    assert limiter.try_acquire("alice")


def test_rate_limiter_is_atomic_under_concurrency() -> None:
    limiter = LoginRateLimiter(max_attempts=5)
    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: limiter.try_acquire("alice"), range(50)))
    assert results.count(True) == 5


def test_rate_limiter_memory_is_bounded() -> None:
    limiter = LoginRateLimiter(max_keys=100)
    for i in range(1000):
        limiter.try_acquire(f"user{i}")
    assert len(limiter._attempts) == 100


# --- Integration: login flow ---------------------------------------------------------------


def test_anonymous_is_redirected_to_login(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2F"


def test_htmx_request_gets_hx_redirect(client: TestClient) -> None:
    response = client.get("/", headers={"HX-Request": "true"}, follow_redirects=False)
    assert response.status_code == 204
    assert response.headers["HX-Redirect"].startswith("/login")


def test_login_success_redirects_to_next(client: TestClient, user: User) -> None:
    token = get_csrf(client, "/login?next=/books")
    response = client.post(
        "/login",
        data={"username": "alice", "password": TEST_PASSWORD, "csrf_token": token, "next": "/x"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/x"
    page = client.get("/")
    assert page.status_code == 200
    assert 'class="tabbar"' in page.text  # only shown when logged in


def test_login_rejects_offsite_next(client: TestClient, user: User) -> None:
    token = get_csrf(client)
    response = client.post(
        "/login",
        data={
            "username": "alice",
            "password": TEST_PASSWORD,
            "csrf_token": token,
            "next": "https://evil.example",
        },
        follow_redirects=False,
    )
    assert response.headers["location"] == "/"


def test_login_wrong_password(client: TestClient, user: User) -> None:
    token = get_csrf(client)
    response = client.post(
        "/login", data={"username": "alice", "password": "nope", "csrf_token": token}
    )
    assert response.status_code == 401
    assert "Incorrect username or password" in response.text
    assert client.get("/", follow_redirects=False).status_code == 303


def test_login_requires_csrf(client: TestClient, user: User) -> None:
    client.get("/login")  # creates a session with a token, but we don't send it back
    response = client.post("/login", data={"username": "alice", "password": TEST_PASSWORD})
    assert response.status_code == 403


def test_login_rejects_wrong_csrf(client: TestClient, user: User) -> None:
    client.get("/login")
    response = client.post(
        "/login", data={"username": "alice", "password": TEST_PASSWORD, "csrf_token": "forged"}
    )
    assert response.status_code == 403


def test_csrf_header_accepted(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/")
    response = auth_client.post("/logout", headers={"X-CSRF-Token": token}, follow_redirects=False)
    assert response.status_code == 303


def _post_login(client: TestClient, token: str, username: str, password: str) -> int:
    data = {"username": username, "password": password, "csrf_token": token}
    return client.post("/login", data=data, follow_redirects=False).status_code


def test_login_rate_limited_per_username(client: TestClient, db: Session, user: User) -> None:
    create_user(db, "bob", TEST_PASSWORD)
    token = get_csrf(client)
    for _ in range(5):
        assert _post_login(client, token, "alice", "wrong") == 401
    assert _post_login(client, token, "alice", TEST_PASSWORD) == 429
    assert _post_login(client, token, " ALICE ", TEST_PASSWORD) == 429  # same account
    # Everyone shares one IP behind Docker; another user must still be able to sign in.
    assert _post_login(client, token, "bob", TEST_PASSWORD) == 303


def test_successful_login_clears_only_that_user(
    client: TestClient, db: Session, user: User
) -> None:
    create_user(db, "bob", TEST_PASSWORD)
    token = get_csrf(client)
    for _ in range(4):
        _post_login(client, token, "alice", "wrong")
    assert _post_login(client, token, "bob", TEST_PASSWORD) == 303
    token = get_csrf(client)
    assert _post_login(client, token, "alice", "wrong") == 401
    assert _post_login(client, token, "alice", TEST_PASSWORD) == 429


def test_return_to_page_with_query_after_login(client: TestClient) -> None:
    response = client.get("/?genre=3", follow_redirects=False)
    assert response.headers["location"] == "/login?next=%2F%3Fgenre%3D3"


def test_htmx_redirect_returns_to_current_page(client: TestClient) -> None:
    headers = {"HX-Request": "true", "HX-Current-URL": "http://testserver/?shelf=2"}
    response = client.get("/", headers=headers, follow_redirects=False)
    assert response.headers["HX-Redirect"] == "/login?next=%2F%3Fshelf%3D2"


def test_logout_clears_session(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/")
    response = auth_client.post("/logout", data={"csrf_token": token}, follow_redirects=False)
    assert response.headers["location"] == "/login"
    assert auth_client.get("/", follow_redirects=False).status_code == 303


def test_logout_requires_csrf(auth_client: TestClient) -> None:
    assert auth_client.post("/logout").status_code == 403


def test_deleted_user_session_is_rejected(auth_client: TestClient, db: Session, user: User) -> None:
    db.delete(user)
    db.commit()
    assert auth_client.get("/", follow_redirects=False).status_code == 303


def test_login_replaces_pre_login_csrf_token(client: TestClient, user: User) -> None:
    before = get_csrf(client)
    login(client)
    assert get_csrf(client, "/") != before


def test_password_change_logs_out_existing_sessions(
    auth_client: TestClient, db: Session, user: User
) -> None:
    assert auth_client.get("/", follow_redirects=False).status_code == 200
    set_password(db, "alice", "a-brand-new-password")
    assert auth_client.get("/", follow_redirects=False).status_code == 303


def test_session_cookie_flags(client: TestClient, user: User) -> None:
    token = get_csrf(client)
    response = client.post(
        "/login",
        data={"username": "alice", "password": TEST_PASSWORD, "csrf_token": token},
        follow_redirects=False,
    )
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
