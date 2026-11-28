import io
import zipfile
from urllib.parse import unquote

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import EBOOK, Book, User
from app.services import ebooks
from app.services.epub import EpubError, parse_epub
from app.services.lookup import OPEN_LIBRARY_URL
from tests.conftest import get_csrf, login
from tests.epub_factory import CONTAINER, make_epub, make_opf

# --- EPUB parsing -------------------------------------------------------------------------------


def test_parse_epub3_metadata_and_cover() -> None:
    meta = parse_epub(make_epub())
    assert meta.title == "The Left Hand of Darkness"
    assert meta.authors == ["Ursula K. Le Guin"]
    assert meta.isbn13 == "9780441478125"
    assert (meta.publisher, meta.year, meta.language) == ("Ace Books", 1969, "en")
    assert meta.subjects == ["Science fiction", "Gender"]
    assert meta.description == "A lone human envoy on a frozen world."
    assert meta.cover and meta.cover[:2] == b"\xff\xd8"  # JPEG


@pytest.mark.parametrize("style", ["epub2", "filename"])
def test_cover_found_by_epub2_meta_or_filename(style: str) -> None:
    assert parse_epub(make_epub(make_opf(cover_style=style))).cover


def test_no_cover_is_fine() -> None:
    assert parse_epub(make_epub(make_opf(cover_style="none"), cover=False)).cover is None


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [
        ("urn:isbn:9780441478125", "9780441478125"),
        ("978-0-441-47812-5", "9780441478125"),
        ("0441478123", "9780441478125"),
        ("urn:uuid:12345678-1234-1234-1234-123456789abc", None),
    ],
)
def test_isbn_extraction(identifier: str, expected: str | None) -> None:
    assert parse_epub(make_epub(make_opf(identifier=identifier))).isbn13 == expected


def test_opf_in_root_folder() -> None:
    opf = make_opf().replace("images/cover.jpg", "OEBPS/images/cover.jpg")
    assert parse_epub(make_epub(opf, opf_path="content.opf")).cover


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"not a zip", "isn't an EPUB"),
        (make_epub(opf="<package><unclosed>"), "isn't valid XML"),
    ],
)
def test_rejects_broken_files(data: bytes, message: str) -> None:
    with pytest.raises(EpubError, match=message):
        parse_epub(data)


def test_rejects_missing_container() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
    with pytest.raises(EpubError, match=r"missing META-INF/container\.xml"):
        parse_epub(buffer.getvalue())


def test_rejects_xml_entity_attacks() -> None:
    billion_laughs = (
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
        '<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]>'
        '<package xmlns="http://www.idpf.org/2007/opf"><metadata>&lol2;</metadata></package>'
    )
    with pytest.raises(EpubError):
        parse_epub(make_epub(opf=billion_laughs))
    xxe = (
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
        '<package xmlns="http://www.idpf.org/2007/opf"><metadata>&e;</metadata></package>'
    )
    with pytest.raises(EpubError):
        parse_epub(make_epub(opf=xxe))


def test_rejects_zip_bomb() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("META-INF/container.xml", CONTAINER.format(opf="c.opf"))
        zf.writestr("bomb.bin", b"\0" * (600 * 1024 * 1024 // 100))  # compresses to almost nothing
        for i in range(100):
            zf.writestr(f"bomb{i}.bin", b"\0" * (6 * 1024 * 1024))
    with pytest.raises(EpubError, match="too large once unpacked"):
        parse_epub(buffer.getvalue())


# --- Storing ----------------------------------------------------------------------------------


def test_store_ebook(app: FastAPI, db: Session, user: User) -> None:
    data_dir = app.state.settings.data_dir
    result = ebooks.store_ebook(db, data_dir, make_epub(), "left-hand.epub", user)
    book = result.book
    assert book is not None and book.format == EBOOK and book.location_id is None
    assert book.cover_path == f"{book.id}.jpg"
    assert ebooks.ebook_file(data_dir, book.id).read_bytes()[:2] == b"PK"
    assert book.ebook_filename == "left-hand.epub" and book.ebook_size and book.ebook_sha256


def test_same_file_twice_is_a_duplicate(app: FastAPI, db: Session, user: User) -> None:
    data_dir = app.state.settings.data_dir
    first = ebooks.store_ebook(db, data_dir, make_epub(), "a.epub", user)
    second = ebooks.store_ebook(db, data_dir, make_epub(), "b.epub", user)
    assert second.book is None and second.duplicate_of is not None
    assert first.book is not None and second.duplicate_of.id == first.book.id


def test_title_falls_back_to_filename(app: FastAPI, db: Session, user: User) -> None:
    result = ebooks.store_ebook(
        db,
        app.state.settings.data_dir,
        make_epub(make_opf(title="")),
        "the_dispossessed.epub",
        user,
    )
    assert result.book is not None and result.book.title == "the dispossessed"


def test_download_name_is_safe() -> None:
    book = Book(title='What/If? "Serious" answers', authors="Randall Munroe, Someone Else")
    assert ebooks.download_name(book) == "What If Serious answers - Randall Munroe.epub"


# --- Web ----------------------------------------------------------------------------------------


def _upload(client: TestClient, *files: tuple[str, bytes]) -> object:
    token = get_csrf(client, "/ebooks/upload")
    return client.post(
        "/ebooks/upload",
        data={"csrf_token": token},
        files=[("files", (name, data, "application/epub+zip")) for name, data in files],
    )


@respx.mock
def test_admin_upload_flow(auth_client: TestClient, db: Session) -> None:
    respx.get(OPEN_LIBRARY_URL).respond(json={})  # background enrichment finds nothing
    respx.get(url__regex=r"https://openlibrary\.org/search\.json.*").respond(json={"docs": []})
    respx.get(url__regex=r"https://www\.googleapis\.com/.*").respond(json={"totalItems": 0})
    response = _upload(
        auth_client,
        ("left-hand.epub", make_epub()),
        ("notes.txt", b"hello"),
        ("broken.epub", b"not a zip"),
    )
    assert response.status_code == 200  # type: ignore[attr-defined]
    text = response.text  # type: ignore[attr-defined]
    assert "The Left Hand of Darkness" in text
    assert "Only .epub files" in text and "isn&#39;t an EPUB" in text
    book = db.query(Book).one()
    page = auth_client.get(f"/books/{book.id}")
    assert "eBook" in page.text and f"/books/{book.id}/download" in page.text
    library = auth_client.get("/library?format=ebook")
    assert "ebook-badge" in library.text


def test_members_cannot_upload_or_delete_ebooks(
    client: TestClient, member: User, db: Session, app: FastAPI
) -> None:
    result = ebooks.store_ebook(db, app.state.settings.data_dir, make_epub(), "x.epub", None)
    assert result.book is not None
    login(client, "bob")
    assert client.get("/ebooks/upload").status_code == 403
    token = get_csrf(client, "/")
    assert (
        client.post(f"/books/{result.book.id}/delete", data={"csrf_token": token}).status_code
        == 403
    )
    page = client.get(f"/books/{result.book.id}")
    assert "Delete" not in page.text.split('class="form-actions"')[1]
    # ...but members can download.
    assert client.get(f"/books/{result.book.id}/download").status_code == 200


def test_download(auth_client: TestClient, db: Session, app: FastAPI, user: User) -> None:
    result = ebooks.store_ebook(db, app.state.settings.data_dir, make_epub(), "x.epub", user)
    assert result.book is not None
    response = auth_client.get(f"/books/{result.book.id}/download")
    assert response.headers["content-type"] == "application/epub+zip"
    disposition = unquote(response.headers["content-disposition"])
    assert "The Left Hand of Darkness - Ursula K. Le Guin.epub" in disposition
    assert response.content[:2] == b"PK"


def test_download_404_for_physical_books(auth_client: TestClient, db: Session) -> None:
    book = Book(title="Paper")
    db.add(book)
    db.commit()
    assert auth_client.get(f"/books/{book.id}/download").status_code == 404


def test_admin_delete_removes_file(
    auth_client: TestClient, db: Session, app: FastAPI, user: User
) -> None:
    data_dir = app.state.settings.data_dir
    result = ebooks.store_ebook(db, data_dir, make_epub(), "x.epub", user)
    assert result.book is not None
    path = ebooks.ebook_file(data_dir, result.book.id)
    token = get_csrf(auth_client, "/")
    auth_client.post(f"/books/{result.book.id}/delete", data={"csrf_token": token})
    assert not path.exists()


def test_editing_ebook_never_sets_location(
    auth_client: TestClient, db: Session, app: FastAPI, user: User
) -> None:
    from app.services import locations

    loc = locations.create_location(db, "Study")
    result = ebooks.store_ebook(db, app.state.settings.data_dir, make_epub(), "x.epub", user)
    assert result.book is not None
    token = get_csrf(auth_client, f"/books/{result.book.id}/edit")
    auth_client.post(
        f"/books/{result.book.id}",
        data={"title": "Renamed", "location_id": str(loc.id), "csrf_token": token},
    )
    db.refresh(result.book)
    assert (result.book.title, result.book.location_id) == ("Renamed", None)


def test_duplicate_isbn_warning_mentions_ebook(
    auth_client: TestClient, db: Session, app: FastAPI, user: User
) -> None:
    ebooks.store_ebook(db, app.state.settings.data_dir, make_epub(), "x.epub", user)
    token = get_csrf(auth_client, "/books/new")
    response = auth_client.post(
        "/books", data={"title": "Left Hand", "isbn": "9780441478125", "csrf_token": token}
    )
    assert response.status_code == 409 and "1 as an eBook" in response.text
