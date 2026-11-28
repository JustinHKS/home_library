import csv
import io

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Book, User
from app.services import genres, locations
from app.services.export import COLUMNS, safe_cell

# --- CSV export ------------------------------------------------------------------------------


def _rows(text: str) -> list[list[str]]:
    assert text.startswith("﻿")  # BOM so Excel reads UTF-8
    return list(csv.reader(io.StringIO(text.lstrip("﻿"))))


def test_export_all(auth_client: TestClient, db: Session, user: User) -> None:
    genre = genres.create_genre(db, "Sci-Fi")
    loc = locations.create_location(db, "Study", "A", "2")
    db.add_all(
        [
            Book(title="Dune", authors="Frank Herbert", isbn13="9780441172719", year=1965,
                 genre=genre, location=loc, added_by=user),
            Book(title="Émile", authors="Rousseau"),
        ]
    )  # fmt: skip
    db.commit()
    response = auth_client.get("/export.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert 'attachment; filename="library-' in response.headers["content-disposition"]
    rows = _rows(response.text)
    assert rows[0] == COLUMNS
    dune = dict(zip(COLUMNS, rows[1], strict=True))
    assert dune["title"] == "Dune" and dune["genre"] == "Sci-Fi"
    assert dune["location"] == "Study > A > 2" and dune["shelf"] == "2"
    assert dune["added_by"] == "alice"
    assert rows[2][COLUMNS.index("title")] == "Émile"


def test_export_honours_filters(auth_client: TestClient, db: Session) -> None:
    db.add_all([Book(title="Dune"), Book(title="Emma")])
    db.commit()
    rows = _rows(auth_client.get("/export.csv?q=emma").text)
    assert [r[COLUMNS.index("title")] for r in rows[1:]] == ["Emma"]


def test_export_neutralises_formulas(auth_client: TestClient, db: Session) -> None:
    db.add(Book(title='=HYPERLINK("http://evil","click")', notes="+cmd"))
    db.commit()
    rows = _rows(auth_client.get("/export.csv").text)
    assert rows[1][COLUMNS.index("title")].startswith("'=")
    assert rows[1][COLUMNS.index("notes")] == "'+cmd"


def test_safe_cell() -> None:
    assert safe_cell("-1") == "'-1"
    assert safe_cell("@x") == "'@x"
    assert safe_cell("ok") == "ok"
    assert safe_cell(None) == ""
    assert safe_cell(1965) == "1965"


def test_export_requires_login(client: TestClient) -> None:
    assert client.get("/export.csv", follow_redirects=False).status_code == 303


def test_export_streams_large_library(auth_client: TestClient, db: Session) -> None:
    db.add_all([Book(title=f"Book {i:04}") for i in range(450)])
    db.commit()
    rows = _rows(auth_client.get("/export.csv").text)
    assert len(rows) == 451


# --- Error pages ------------------------------------------------------------------------------


def test_404_page_for_browsers(auth_client: TestClient) -> None:
    response = auth_client.get("/books/999", headers={"Accept": "text/html"})
    assert response.status_code == 404
    assert "Not found" in response.text and "<html" in response.text


def test_404_json_for_htmx_and_api(auth_client: TestClient) -> None:
    response = auth_client.get("/books/999", headers={"HX-Request": "true", "Accept": "text/html"})
    assert response.status_code == 404
    assert response.json() == {"detail": "Book not found"}
    assert auth_client.get("/nope").json() == {"detail": "Not Found"}


def test_403_page(client: TestClient, member: User) -> None:
    from tests.conftest import login

    login(client, "bob")
    response = client.get("/admin/invites", headers={"Accept": "text/html"})
    assert response.status_code == 403
    assert "Not allowed" in response.text


def test_422_page(auth_client: TestClient) -> None:
    response = auth_client.get("/books/not-a-number", headers={"Accept": "text/html"})
    assert response.status_code == 422
    assert "weren&#39;t valid" in response.text


def test_500_page(app: FastAPI) -> None:
    boom = APIRouter()

    @boom.get("/boom")
    def _boom() -> None:
        raise RuntimeError("kaboom")

    app.include_router(boom)
    with TestClient(app, raise_server_exceptions=False) as c:
        response = c.get("/boom", headers={"Accept": "text/html"})
    assert response.status_code == 500
    assert "Something went wrong" in response.text
    assert "kaboom" not in response.text  # never leak internals


def test_favicon_and_manifest(client: TestClient) -> None:
    assert client.get("/favicon.ico").headers["content-type"] == "image/png"
    manifest = client.get("/static/manifest.webmanifest")
    assert manifest.status_code == 200
    assert '"display": "standalone"' in manifest.text
