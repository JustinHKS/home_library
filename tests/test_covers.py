import io
from pathlib import Path

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.orm import Session

from app.models import Book
from app.services import covers
from app.services.lookup import make_client
from tests.conftest import get_csrf, make_image

COVER = "https://covers.openlibrary.org/b/id/1-L.jpg"


def _jpeg_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as img:
        assert img.format == "JPEG"
        return img.size


# --- URL allowlist (SSRF guard) ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://covers.openlibrary.org/b/id/1-L.jpg", True),
        ("https://ia800.us.archive.org/view/x.jpg", True),
        ("https://books.google.com/books/content?id=x", True),
        ("https://lh3.googleusercontent.com/x", True),
        ("http://covers.openlibrary.org/b/id/1-L.jpg", False),  # not HTTPS
        ("https://192.168.1.1/admin", False),
        ("https://localhost/x", False),
        ("https://evil.com/covers.openlibrary.org", False),
        ("https://covers.openlibrary.org.evil.com/x", False),
        ("https://notarchive.org/x", False),
        ("file:///etc/passwd", False),
    ],
)
def test_is_allowed_url(url: str, allowed: bool) -> None:
    assert covers.is_allowed_url(url) is allowed


# --- Image processing -----------------------------------------------------------------------------


def test_process_resizes_to_jpeg(tmp_path: Path) -> None:
    dest = tmp_path / "1.jpg"
    covers.process_image(make_image(1200, 1800, "PNG"), dest)
    assert _jpeg_size(dest) == (600, 900)


def test_process_flattens_transparency(tmp_path: Path) -> None:
    dest = tmp_path / "1.jpg"
    covers.process_image(make_image(100, 150, "PNG", mode="RGBA"), dest)
    assert _jpeg_size(dest) == (100, 150)


@pytest.mark.parametrize("data", [b"not an image", b"", make_image(1, 1, "GIF", mode="L")])
def test_process_rejects_bad_images(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(covers.CoverError):
        covers.process_image(data, tmp_path / "1.jpg")
    assert not (tmp_path / "1.jpg").exists()


def test_process_rejects_decompression_bomb(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    Image.new("L", (8000, 8000)).save(buffer, "PNG")  # tiny file, 64M pixels
    with pytest.raises(covers.CoverError, match="too large"):
        covers.process_image(buffer.getvalue(), tmp_path / "1.jpg")


# --- Download ---------------------------------------------------------------------------------


@respx.mock
async def test_download_follows_allowed_redirect() -> None:
    respx.get(COVER).respond(302, headers={"location": "https://ia800.us.archive.org/x.jpg"})
    respx.get("https://ia800.us.archive.org/x.jpg").respond(
        content=make_image(), headers={"content-type": "image/jpeg"}
    )
    async with make_client() as client:
        assert len(await covers.download(client, COVER)) > 100


@respx.mock
async def test_download_refuses_redirect_to_internal_host() -> None:
    respx.get(COVER).respond(302, headers={"location": "http://192.168.1.1/secret"})
    internal = respx.get("http://192.168.1.1/secret")
    async with make_client() as client:
        with pytest.raises(covers.CoverError, match="known cover source"):
            await covers.download(client, COVER)
    assert not internal.called


@respx.mock
async def test_download_rejects_non_image_and_oversize(monkeypatch: pytest.MonkeyPatch) -> None:
    respx.get(COVER).respond(content=b"<html>", headers={"content-type": "text/html"})
    async with make_client() as client:
        with pytest.raises(covers.CoverError, match="did not return an image"):
            await covers.download(client, COVER)
    monkeypatch.setattr(covers, "MAX_DOWNLOAD_BYTES", 1000)
    respx.get(COVER).respond(content=b"x" * 5000, headers={"content-type": "image/jpeg"})
    async with make_client() as client:
        with pytest.raises(covers.CoverError, match="too large"):
            await covers.download(client, COVER)


@respx.mock
async def test_cache_cover_records_path(app: FastAPI, db: Session) -> None:
    book = Book(title="Dune", cover_url_source=COVER)
    db.add(book)
    db.commit()
    respx.get(COVER).respond(content=make_image(), headers={"content-type": "image/jpeg"})
    data_dir = app.state.settings.data_dir
    async with make_client() as client:
        assert await covers.cache_cover(app.state.sessionmaker, client, data_dir, book.id, COVER)
    db.refresh(book)
    assert book.cover_path == f"{book.id}.jpg"
    assert covers.cover_file(data_dir, book.id).is_file()


@respx.mock
async def test_cache_cover_failure_is_quiet(app: FastAPI, db: Session) -> None:
    book = Book(title="Dune", cover_url_source=COVER)
    db.add(book)
    db.commit()
    respx.get(COVER).mock(side_effect=httpx.ConnectError("offline"))
    async with make_client() as client:
        ok = await covers.cache_cover(
            app.state.sessionmaker, client, app.state.settings.data_dir, book.id, COVER
        )
    assert not ok
    db.refresh(book)
    assert book.cover_path is None


# --- Web --------------------------------------------------------------------------------------


def test_upload_cover_photo_on_add(auth_client: TestClient, db: Session, app: FastAPI) -> None:
    token = get_csrf(auth_client, "/books/new")
    response = auth_client.post(
        "/books",
        data={"title": "Old book", "csrf_token": token},
        files={"cover_file": ("photo.png", make_image(800, 1200, "PNG"), "image/png")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    book = db.query(Book).one()
    assert book.cover_path == f"{book.id}.jpg"
    image = auth_client.get(f"/covers/{book.id}.jpg")
    assert image.status_code == 200
    assert "immutable" in image.headers["cache-control"]
    detail = auth_client.get(f"/books/{book.id}")
    assert f"/covers/{book.id}.jpg?v=" in detail.text


def test_bad_upload_keeps_book_and_warns(auth_client: TestClient, db: Session) -> None:
    token = get_csrf(auth_client, "/books/new")
    response = auth_client.post(
        "/books",
        data={"title": "Old book", "csrf_token": token},
        files={"cover_file": ("notes.txt", b"hello", "text/plain")},
    )
    assert "cover photo couldn" in response.text
    assert db.query(Book).one().cover_path is None


def test_remove_cover_and_delete_cleans_file(
    auth_client: TestClient, db: Session, app: FastAPI
) -> None:
    book = Book(title="Dune")
    db.add(book)
    db.commit()
    covers.store_upload(db, app.state.settings.data_dir, book, make_image())
    path = covers.cover_file(app.state.settings.data_dir, book.id)
    assert path.is_file()
    token = get_csrf(auth_client, f"/books/{book.id}/edit")
    auth_client.post(
        f"/books/{book.id}", data={"title": "Dune", "remove_cover": "1", "csrf_token": token}
    )
    db.refresh(book)
    assert book.cover_path is None and not path.exists()

    covers.store_upload(db, app.state.settings.data_dir, book, make_image())
    auth_client.post(f"/books/{book.id}/delete", data={"csrf_token": token})
    assert not path.exists()


def test_cover_route_requires_login_and_404s(client: TestClient, auth_client: TestClient) -> None:
    assert auth_client.get("/covers/999.jpg").status_code == 404
    auth_client.cookies.clear()
    assert auth_client.get("/covers/1.jpg", follow_redirects=False).status_code == 303
