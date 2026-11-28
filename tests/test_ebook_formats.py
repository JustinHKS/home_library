import struct

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Book, User
from app.services import ebooks
from app.services.ebook_formats import parse_ebook, sniff
from app.services.epub import EpubError
from tests.conftest import get_csrf
from tests.ebook_factories import make_mobi, make_pdf


def test_pdf_metadata_isbn_and_cover() -> None:
    meta = parse_ebook(make_pdf(), "pdf")
    assert meta.title == "Made to Stick"
    assert meta.authors == ["Chip Heath", "Dan Heath"]
    assert meta.isbn13 == "9781400064281"  # found in the page text
    assert meta.year is None  # the file's CreationDate isn't the publication year
    assert meta.subjects == ["Marketing", "Psychology"]
    assert meta.cover and meta.cover[:2] == b"\xff\xd8"  # first page rendered as JPEG


def test_mobi_metadata_and_cover() -> None:
    meta = parse_ebook(make_mobi(), "mobi")
    assert meta.title == "Influence"
    assert meta.authors == ["Robert B. Cialdini"]
    assert (meta.isbn13, meta.publisher, meta.year) == ("9780061899874", "Harper Business", 2009)
    assert meta.subjects == ["Persuasion"] and meta.description == "Why people say yes ."
    assert meta.cover and meta.cover[:2] == b"\xff\xd8"


def test_azw3_uses_the_same_container() -> None:
    assert parse_ebook(make_mobi(title="Mindset", with_cover=False), "azw3").title == "Mindset"


@pytest.mark.parametrize(
    ("data", "ext"),
    [(b"%PDF-1.4 but not really", "mobi"), (b"not a pdf", "pdf"), (b"PK\x03\x04", "pdf")],
)
def test_content_must_match_extension(data: bytes, ext: str) -> None:
    assert sniff(data, ext) is None
    with pytest.raises(EpubError, match="isn't a valid"):
        parse_ebook(data, ext)


def test_damaged_files_are_rejected_cleanly() -> None:
    broken_pdf = make_pdf()[:200]
    with pytest.raises(EpubError):
        parse_ebook(broken_pdf, "pdf")
    mobi = bytearray(make_mobi())
    struct.pack_into(">H", mobi, 76, 5000)  # claims far more records than exist
    with pytest.raises(EpubError, match="damaged"):
        parse_ebook(bytes(mobi), "mobi")


def test_store_pdf_keeps_extension(app: FastAPI, db: Session, user: User) -> None:
    data_dir = app.state.settings.data_dir
    result = ebooks.store_ebook(db, data_dir, make_pdf(), "made-to-stick.pdf", user)
    book = result.book
    assert book is not None and book.ebook_extension == "pdf"
    assert ebooks.ebook_file(data_dir, book.id, "pdf").read_bytes()[:5] == b"%PDF-"
    assert ebooks.download_name(book) == "Made to Stick - Chip Heath.pdf"


def test_deferred_cover_is_returned_not_stored(app: FastAPI, db: Session, user: User) -> None:
    result = ebooks.store_ebook(
        db, app.state.settings.data_dir, make_mobi(), "influence.mobi", user, defer_cover=True
    )
    assert result.book is not None and result.book.cover_path is None and result.pending_cover


def test_unsupported_extension(app: FastAPI, db: Session, user: User) -> None:
    result = ebooks.store_ebook(db, app.state.settings.data_dir, b"%PDF-", "notes.docx", user)
    assert result.error and "Unsupported" in result.error


def test_upload_mixed_formats_via_htmx(auth_client: TestClient, db: Session) -> None:
    from tests.epub_factory import make_epub

    token = get_csrf(auth_client, "/ebooks/upload")
    files = [
        ("files", ("a.epub", make_epub(), "application/epub+zip")),
        ("files", ("b.pdf", make_pdf(), "application/pdf")),
        ("files", ("c.mobi", make_mobi(), "application/x-mobipocket-ebook")),
        ("files", ("d.epub", make_epub(), "application/epub+zip")),  # same as a.epub
        ("files", ("e.txt", b"hello", "text/plain")),
    ]
    page = auth_client.post(
        "/ebooks/upload", data={"csrf_token": token}, files=files, headers={"HX-Request": "true"}
    )
    assert page.status_code == 200 and "<html" not in page.text
    assert "Done: added 3 ebooks" in page.text
    assert "1 already in your library" in page.text and "1 couldn" in page.text
    formats = sorted(b.ebook_extension for b in db.query(Book).all())
    assert formats == ["epub", "mobi", "pdf"]
    # The background tasks attached the embedded/rendered covers.
    assert all(b.cover_path for b in db.query(Book).all())


def test_download_pdf(auth_client: TestClient, db: Session, app: FastAPI, user: User) -> None:
    result = ebooks.store_ebook(db, app.state.settings.data_dir, make_pdf(), "x.pdf", user)
    assert result.book is not None
    response = auth_client.get(f"/books/{result.book.id}/download")
    assert response.headers["content-type"] == "application/pdf"
    assert response.content[:5] == b"%PDF-"


def test_client_disconnect_is_not_a_server_error(app: FastAPI) -> None:
    from fastapi import APIRouter
    from starlette.requests import ClientDisconnect

    router = APIRouter()

    @router.post("/gone")
    def _gone() -> None:
        raise ClientDisconnect()

    app.include_router(router)
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.post("/gone").status_code == 499


def test_pdf_author_commas_stay_in_one_name() -> None:
    meta = parse_ebook(make_pdf(author="Cialdini, Robert"), "pdf")
    assert meta.authors == ["Cialdini, Robert"]


def test_pdf_lowercase_isbn_label() -> None:
    assert parse_ebook(make_pdf(text="isbn 978-1-4000-6428-1"), "pdf").isbn13 == "9781400064281"


def test_store_cover_later_skips_deleted_books(app: FastAPI, db: Session, user: User) -> None:
    from app.services import covers
    from tests.conftest import make_image

    data_dir = app.state.settings.data_dir
    result = ebooks.store_ebook(db, data_dir, make_mobi(), "i.mobi", user, defer_cover=True)
    assert result.book is not None
    book_id = result.book.id
    db.delete(result.book)
    db.commit()
    ebooks.store_cover_later(app.state.sessionmaker, data_dir, book_id, make_image())
    assert not covers.cover_file(data_dir, book_id).exists()


@pytest.mark.parametrize("label", ["ISBN 13:", "ISBN13:", "ISBN-13", "ISBN 10:"])
def test_pdf_isbn_label_variants(label: str) -> None:
    isbn = "0-306-40615-2" if "10" in label else "978-0-306-40615-7"
    meta = parse_ebook(make_pdf(text=f"{label} {isbn}"), "pdf")
    assert meta.isbn13 == "9780306406157"


def test_mobi_with_overstated_exth_count_still_parses() -> None:
    data = bytearray(make_mobi(with_cover=False))
    rec0 = struct.unpack_from(">I", data, 78)[0]
    exth = data.index(b"EXTH", rec0)
    count = struct.unpack_from(">I", data, exth + 8)[0]
    struct.pack_into(">I", data, exth + 8, count + 5)  # claims 5 more records than exist
    meta = parse_ebook(bytes(data), "mobi")
    assert meta.title == "Influence" and meta.authors == ["Robert B. Cialdini"]


def test_pdf_with_unrenderable_first_page_keeps_metadata() -> None:
    tiny = make_pdf().replace(b"/MediaBox [0 0 300 450]", b"/MediaBox [0 0 0.1 0.1]")
    meta = parse_ebook(tiny, "pdf")
    assert meta.title == "Made to Stick"  # stored, just without a cover
