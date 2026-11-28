import io
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.main import create_app
from app.models import User
from app.services.users import create_user

ROOT = Path(__file__).resolve().parent.parent
TEST_PASSWORD = "correct-horse-battery"


def run_migrations(app: FastAPI) -> None:
    """Build the schema with Alembic (not create_all), so every test also exercises migrations."""
    cfg = Config(ROOT / "alembic.ini")
    cfg.attributes["configure_logger"] = False
    with app.state.engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # No embedding model in tests (no download): recommendation tests inject a fake embedder.
    return Settings(secret_key="test-secret", data_dir=tmp_path, semantic_search=False)


@pytest.fixture
def app(settings: Settings) -> Iterator[FastAPI]:
    application = create_app(settings)
    run_migrations(application)
    yield application
    application.state.engine.dispose()


@pytest.fixture
def db(app: FastAPI) -> Iterator[Session]:
    with app.state.sessionmaker() as session:
        yield session


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


@pytest.fixture
def user(db: Session) -> User:
    """An admin, like every user made with the CLI."""
    return create_user(db, "alice", TEST_PASSWORD, is_admin=True)


@pytest.fixture
def member(db: Session) -> User:
    """A regular user, like everyone who joins through an invite."""
    return create_user(db, "bob", TEST_PASSWORD)


def get_csrf(client: TestClient, path: str = "/login") -> str:
    """Read the CSRF token from a page: a hidden form field, or the htmx header on <body>."""
    html = client.get(path).text
    match = re.search(r'name="csrf_token" value="([^"]+)"', html) or re.search(
        r'"X-CSRF-Token": "([^"]+)"', html
    )
    assert match, f"no CSRF token on {path}"
    return match.group(1)


def login(client: TestClient, username: str = "alice", password: str = TEST_PASSWORD) -> None:
    token = get_csrf(client)
    response = client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text


@pytest.fixture
def auth_client(client: TestClient, user: User) -> TestClient:
    login(client)
    return client


def make_image(width: int = 300, height: int = 450, fmt: str = "JPEG", mode: str = "RGB") -> bytes:
    """A small valid image, generated in memory."""
    from PIL import Image

    buffer = io.BytesIO()
    color = (30, 90, 160, 255) if mode == "RGBA" else (30, 90, 160)
    Image.new(mode, (width, height), color[: len(mode)]).save(buffer, fmt)
    return buffer.getvalue()
