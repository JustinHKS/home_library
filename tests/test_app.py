import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import DEV_SECRET_KEY, Settings

STATIC_ASSETS = (
    "/static/vendor/pico.min.css",
    "/static/vendor/htmx.min.js",
    "/static/css/app.css",
)


def test_healthz(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_index_renders(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Home Library" in response.text


@pytest.mark.parametrize("path", STATIC_ASSETS)
def test_static_assets_served(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 200


def test_production_rejects_placeholder_secret() -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(https_only=True, secret_key=DEV_SECRET_KEY)


def test_production_accepts_real_secret() -> None:
    assert Settings(https_only=True, secret_key="a-long-random-value").https_only
