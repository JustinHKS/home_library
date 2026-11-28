import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.main import create_app
from app.models import Book, User
from app.services.backup import create_backup, list_backups
from tests.conftest import TEST_PASSWORD, get_csrf, run_migrations

# --- Backups -------------------------------------------------------------------------------


def test_backup_is_a_consistent_copy(app: FastAPI, db: Session) -> None:
    db.add(Book(title="Dune"))
    db.commit()
    data_dir = app.state.settings.data_dir
    (data_dir / "covers").mkdir(exist_ok=True)
    (data_dir / "covers" / "1.jpg").write_bytes(b"jpeg")
    result = create_backup(data_dir)
    with sqlite3.connect(result.database) as conn:
        assert conn.execute("SELECT title FROM books").fetchall() == [("Dune",)]
    assert result.covers is not None and result.covers.stat().st_size > 0


def test_backup_rotation(app: FastAPI) -> None:
    data_dir = app.state.settings.data_dir
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for day in range(5):
        create_backup(data_dir, keep=3, now=start + timedelta(days=day))
    names = [p.name for p in list_backups(data_dir)]
    assert names == [
        "library-20260105-000000.db",
        "library-20260104-000000.db",
        "library-20260103-000000.db",
    ]
    assert not (data_dir / "backups" / "covers-20260101-000000.tar.gz").exists()


def test_pre_update_backups_rotate_separately_from_nightly(app: FastAPI) -> None:
    """A busy deploy day must not push the nightly backups out (and vice versa)."""
    data_dir = app.state.settings.data_dir
    (data_dir / "covers").mkdir(exist_ok=True)
    (data_dir / "covers" / "1.jpg").write_bytes(b"jpeg")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for day in range(3):
        create_backup(data_dir, keep=3, now=start + timedelta(days=day))
    for minute in range(10):  # ten deploys in one afternoon
        result = create_backup(
            data_dir, keep=3, now=start + timedelta(days=3, minutes=minute), pre_update=True
        )
        assert result.covers is None  # database only
    assert len(list_backups(data_dir)) == 3  # nightly ones all survived
    assert len(list(data_dir.glob("backups/covers-*.tar.gz"))) == 3
    assert [p.name for p in list_backups(data_dir, pre_update=True)] == [
        "library-pre-update-20260104-000900.db",
        "library-pre-update-20260104-000800.db",
        "library-pre-update-20260104-000700.db",
    ]
    # And a nightly rotation leaves the pre-update snapshots alone.
    create_backup(data_dir, keep=1, now=start + timedelta(days=5))
    assert len(list_backups(data_dir)) == 1
    assert len(list_backups(data_dir, pre_update=True)) == 3


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["backup"], (14, False)),
        (["backup", "--pre-update"], (3, True)),
        (["backup", "--pre-update", "--keep", "5"], (5, True)),
    ],
)
def test_backup_cli_defaults(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: tuple[int, bool]
) -> None:
    from app import cli

    calls: list[tuple[int, bool]] = []

    def fake_backup(data_dir: Path, keep: int, *, pre_update: bool) -> object:
        calls.append((keep, pre_update))
        return create_backup(data_dir, keep=keep, pre_update=pre_update)

    monkeypatch.setattr(cli, "get_settings", lambda: app.state.settings)
    monkeypatch.setattr(cli, "create_backup", fake_backup)
    assert cli.main(argv, session_factory=app.state.sessionmaker) == 0
    assert calls == [expected]


def test_backup_requires_database(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        create_backup(tmp_path)


# --- Security headers ----------------------------------------------------------------------


def test_security_headers(client: TestClient) -> None:
    headers = client.get("/login").headers
    csp = headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp
    assert headers["x-content-type-options"] == "nosniff"
    assert "camera=(self)" in headers["permissions-policy"]
    assert "strict-transport-security" not in headers  # only when HTTPS_ONLY


def test_hsts_in_production(tmp_path: Path) -> None:
    settings = Settings(
        secret_key="prod-secret", data_dir=tmp_path, https_only=True,
        public_base_url="https://books.example.com",
    )  # fmt: skip
    app = create_app(settings)
    run_migrations(app)
    with TestClient(app, base_url="https://testserver") as c:
        assert "max-age" in c.get("/login").headers["strict-transport-security"]


# --- Per-IP login limit behind Cloudflare ----------------------------------------------------


def _attempt(client: TestClient, token: str, username: str, ip: str) -> int:
    data = {"username": username, "password": "wrong", "csrf_token": token}
    return client.post("/login", data=data, headers={"CF-Connecting-IP": ip}).status_code


def test_per_ip_limit_uses_cloudflare_header_when_trusted(app: FastAPI, user: User) -> None:
    app.state.settings.trust_proxy_headers = True
    with TestClient(app) as client:
        token = get_csrf(client)
        # 20 tries spread over many usernames from one IP...
        for i in range(20):
            assert _attempt(client, token, f"user{i}", "203.0.113.9") == 401
        assert _attempt(client, token, "someone-else", "203.0.113.9") == 429
        # ...don't block a different visitor.
        data = {"username": "alice", "password": TEST_PASSWORD, "csrf_token": token}
        response = client.post(
            "/login",
            data=data,
            headers={"CF-Connecting-IP": "198.51.100.7"},
            follow_redirects=False,
        )
        assert response.status_code == 303


def test_cloudflare_header_ignored_unless_trusted(app: FastAPI, user: User) -> None:
    with TestClient(app) as client:
        token = get_csrf(client)
        for i in range(20):
            _attempt(client, token, f"user{i}", f"10.0.0.{i}")  # spoofed, ignored → same client
        assert _attempt(client, token, "other", "10.0.0.99") == 429


def test_ebooks_are_mirrored_once_not_per_backup(app: FastAPI) -> None:
    from datetime import UTC, datetime, timedelta

    data_dir = app.state.settings.data_dir
    (data_dir / "ebooks").mkdir(exist_ok=True)
    (data_dir / "ebooks" / "1.epub").write_bytes(b"PK" + b"x" * 100)
    (data_dir / "ebooks" / "2.pdf.tmp").write_bytes(b"half-written")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    first = create_backup(data_dir, now=start)
    second = create_backup(data_dir, now=start + timedelta(days=1))
    mirror = data_dir / "backups" / "ebooks"
    assert (first.ebooks_added, second.ebooks_added) == (1, 0)
    assert sorted(p.name for p in mirror.iterdir()) == ["1.epub"]  # .tmp skipped
    assert not list((data_dir / "backups").glob("ebooks-*.tar"))
    # Deleting the original keeps the backed-up copy.
    (data_dir / "ebooks" / "1.epub").unlink()
    assert (mirror / "1.epub").read_bytes().startswith(b"PK")


def test_successful_login_does_not_use_up_the_ip_limit(app: FastAPI, user: User) -> None:
    with TestClient(app) as client:
        for _ in range(25):
            token = get_csrf(client)
            data = {"username": "alice", "password": TEST_PASSWORD, "csrf_token": token}
            assert client.post("/login", data=data, follow_redirects=False).status_code == 303
            client.cookies.clear()


def test_reused_book_id_keeps_the_deleted_ebooks_backup(app: FastAPI) -> None:
    from app.services.backup import mirror_ebooks

    data_dir = app.state.settings.data_dir
    (data_dir / "ebooks").mkdir(exist_ok=True)
    original = data_dir / "ebooks" / "10.epub"
    original.write_bytes(b"PK-old-book")
    mirror_ebooks(data_dir)
    original.unlink()  # the book is deleted...
    original.write_bytes(b"PK-new-book")  # ...and a new upload reuses id 10 (same size!)
    mirror_ebooks(data_dir, stamp="20260102-000000")
    mirror = data_dir / "backups" / "ebooks"
    assert (mirror / "10.epub").read_bytes() == b"PK-new-book"
    assert (mirror / "10.epub.replaced-20260102-000000").read_bytes() == b"PK-old-book"


def test_backup_cli_rejects_keep_zero(app: FastAPI, capsys: pytest.CaptureFixture[str]) -> None:
    from app.cli import main

    with pytest.raises(SystemExit):
        main(["backup", "--keep", "0"], session_factory=app.state.sessionmaker)


# --- Static asset cache busting -------------------------------------------------------------


def test_pages_link_static_files_with_a_content_hash(client: TestClient) -> None:
    """Cloudflare caches CSS/JS for hours; a content hash in the URL makes a deploy visible
    straight away instead of serving the old stylesheet."""
    import hashlib
    import re

    from app.templating import STATIC_DIR

    html = client.get("/login").text
    match = re.search(r'href="/static/css/app\.css\?v=([0-9a-f]{10})"', html)
    assert match is not None
    expected = hashlib.sha256((STATIC_DIR / "css/app.css").read_bytes()).hexdigest()[:10]
    assert match.group(1) == expected
    assert client.get(f"/static/css/app.css?v={match.group(1)}").status_code == 200
    assert 'src="/static/js/app.js?v=' in html


def test_static_url_changes_when_the_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from app import templating

    (tmp_path / "a.css").write_text("body{}")
    monkeypatch.setattr(templating, "STATIC_DIR", tmp_path)
    first = templating.static_url("a.css")
    (tmp_path / "a.css").write_text("body{color:red}")
    os.utime(tmp_path / "a.css", ns=(1, 2))  # make sure the mtime differs too
    assert templating.static_url("a.css") != first
    with pytest.raises(ValueError):
        templating.static_url("../secret")
    with pytest.raises(ValueError):
        templating.static_url("missing.css")


def test_static_url_cache_is_per_file_not_per_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two static dirs with a same-named file and identical mtime must not share a hash."""
    import os

    from app import templating

    for name, body in (("one", "a{}"), ("two", "b{}")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.css").write_text(body)
        os.utime(tmp_path / name / "x.css", ns=(5, 5))
    monkeypatch.setattr(templating, "STATIC_DIR", tmp_path / "one")
    first = templating.static_url("x.css")
    monkeypatch.setattr(templating, "STATIC_DIR", tmp_path / "two")
    assert templating.static_url("x.css") != first
