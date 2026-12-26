"""Private reading notes: thoughts, chapter recall, and how a book felt."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.errors import UserError
from app.models import EBOOK, Book, ChapterNote, Reading, Thought, User
from app.services import books, reading, users
from tests.conftest import get_csrf, login


@pytest.fixture
def book(db: Session) -> Book:
    book = Book(title="Dune", authors="Frank Herbert")
    db.add(book)
    db.commit()
    return book


def _start(db: Session, user: User, book: Book, titles: str = "One\nTwo") -> Reading:
    found = reading.start(db, user, book)
    reading.save_setup(db, found, "Why?", titles, 1)
    return found


def _post(client: TestClient, url: str, **data: str) -> str:
    """POST a form, follow the redirect, and return the page."""
    response = client.post(url, data={"csrf_token": get_csrf(client, "/more"), **data})
    assert response.status_code == 200, response.text
    return response.text


# --- Service -------------------------------------------------------------------------------


def test_starting_twice_reuses_the_same_notes(db: Session, user: User, book: Book) -> None:
    r = _start(db, user, book)
    reading.add_thought(db, r, 1, None, "keep me")
    r2 = reading.start(db, user, book)
    reading.save_setup(db, r2, "New?", " A  b \n\nC", 2)
    assert r2.id == r.id
    assert (r2.question, r2.titles, r2.chapter) == ("New?", ["A b", "C"], 2)
    assert [t.text for t in r2.thoughts] == ["keep me"]


def test_bad_input_is_refused_not_cut(db: Session, user: User, book: Book) -> None:
    r = _start(db, user, book)
    for chapter, page, text in [
        (1, None, "x" * 4001),
        (1, None, "  "),
        (0, None, "x"),
        (1, 0, "x"),
    ]:
        with pytest.raises(UserError):
            reading.add_thought(db, r, chapter, page, text)
    assert db.query(Thought).count() == 0


def test_skip_never_replaces_answers(db: Session, user: User, book: Book) -> None:
    r = _start(db, user, book)
    reading.skip_chapter(db, r, 1)
    reading.finish_chapter(db, r, 1, "the point", "", "")  # changed their mind
    reading.skip_chapter(db, r, 1)
    note = db.query(ChapterNote).one()
    assert note.point == "the point" and not note.skipped


def test_chapter_rows(db: Session, user: User, book: Book) -> None:
    r = _start(db, user, book, "One\nTwo\nThree")
    reading.finish_chapter(db, r, 1, "p", "", "")
    reading.add_thought(db, r, 5, None, "beyond the list")
    reading.set_chapter(db, r, 2)
    assert reading.chapter_rows(r) == [
        (1, "Done", 0),
        (2, "Reading now", 0),
        (3, "Not started", 0),
        (5, "In progress", 1),
    ]
    assert r.chapter_name(5) == "Chapter 5"


@pytest.mark.parametrize(
    ("title", "authors", "same"),
    [
        ("The Two Towers", "J.R.R. Tolkien", True),
        ("the two towers: Being the Second Part", "J.R.R. Tolkien, Alan Lee", True),
        ("The Two Towers", "Someone Else", False),
        ("Two Towers", "J.R.R. Tolkien", False),
    ],
)
def test_same_book(title: str, authors: str, same: bool) -> None:
    assert reading.same_book("The Two Towers", "J.R.R. Tolkien", title, authors) is same
    assert reading.same_book(title, authors, "The Two Towers", "J.R.R. Tolkien") is same


def test_different_subtitles_are_different_books() -> None:
    lotr = "The Lord of the Rings: "
    assert not reading.same_book(lotr + "The Two Towers", "T", lotr + "The Return", "T")


def test_every_copy_opens_the_same_notes(db: Session, user: User, member: User) -> None:
    ebook = Book(title="Mindset", authors="Carol Dweck", format=EBOOK)
    paper = Book(title="Mindset: The New Psychology", authors="Carol Dweck, Other")
    db.add_all([ebook, paper])
    db.commit()
    r = _start(db, user, ebook)
    assert reading.find_reading(db, user, paper) is r
    assert reading.start(db, user, paper) is r
    assert reading.find_reading(db, member, paper) is None


def test_notes_outlive_the_book(db: Session, user: User, book: Book) -> None:
    r = _start(db, user, book)
    reading.add_thought(db, r, 1, None, "still true")
    books.delete_book(db, book)
    db.expire_all()
    kept = reading.get_reading(db, user, r.id)
    assert kept is not None and kept.book_id is None
    assert (kept.title, kept.authors) == ("Dune", "Frank Herbert")
    assert [t.text for t in kept.thoughts] == ["still true"]
    # Buying it again finds them; an unrelated book that reuses the old id doesn't.
    other = Book(id=book.id, title="Emma", authors="Jane Austen")
    again = Book(title="Dune", authors="Frank Herbert")
    db.add_all([other, again])
    db.commit()
    assert reading.find_reading(db, user, other) is None
    assert reading.find_reading(db, user, again) is kept


def test_deleting_a_user_deletes_only_their_notes(
    db: Session, user: User, member: User, book: Book
) -> None:
    _start(db, user, book)
    reading.add_thought(db, _start(db, member, book), 1, None, "bob's")
    users.delete_user(db, user, member)
    assert [r.user_id for r in db.query(Reading)] == [user.id]
    assert db.query(Thought).count() == 0


# --- Pages ---------------------------------------------------------------------------------


def test_whole_flow(auth_client: TestClient, book: Book) -> None:
    c, start = auth_client, f"/books/{book.id}/notes"
    assert "Start reading" in c.get(start).text
    page = _post(c, f"{start}/setup", question="Why?", titles="Spice\nWorms", chapter="1")
    assert "1. Spice" in page and "Nothing saved yet" in page
    base = c.get(start).url.path  # now opens the notes themselves
    assert base.startswith("/reading/")

    page = _post(c, f"{base}/thoughts", chapter="1", page="12", text="<b>fear</b> kills")
    assert "Saved. Back to the book." in page and "p. 12" in page
    assert "&lt;b&gt;fear&lt;/b&gt; kills" in page  # untrusted text is escaped
    assert "Reading now" in c.get("/").text

    # Thoughts stay hidden until the chapter has been recalled from memory.
    asking = c.get(f"{base}/chapters/1").text
    assert "Close the book on 1. Spice" in asking and "kills" not in asking
    done = _post(c, f"{base}/chapters/1", point="Water matters", reaction="Yes", to_try="")
    assert "Water matters" in done and "kills" in done and "Start chapter 2" in done

    assert "2. Worms" in _post(c, f"{base}/chapter", chapter="2")
    assert "Water matters" in c.get(f"{base}/recap").text
    # Skipping the last chapter leads to the whole book.
    assert "How did you feel" in _post(c, f"{base}/chapters/2/skip")
    _post(c, f"{base}/book", feeling="It stayed with me")
    assert "It stayed with me" in c.get(f"/books/{book.id}").text
    assert "It stayed with me" in c.get("/reading").text
    assert "Reading now" not in c.get("/").text  # finished

    # Deleting the book from the catalogue leaves the notes alone.
    _post(c, f"/books/{book.id}/delete")
    assert "It stayed with me" in c.get("/reading").text
    assert "It stayed with me" in c.get(f"{base}/book").text
    assert "kills" in c.get(f"{base}/chapters/1").text


def test_correcting_the_title_corrects_the_notes(auth_client: TestClient, book: Book) -> None:
    _post(auth_client, f"/books/{book.id}/notes/book", feeling="Loved it")
    _post(auth_client, f"/books/{book.id}", title="Dune Messiah", authors="Frank Herbert")
    assert "Dune Messiah" in auth_client.get("/reading").text


def test_rejected_start_leaves_nothing_behind(auth_client: TestClient, book: Book) -> None:
    token = get_csrf(auth_client, "/more")
    for path, data in (("setup", {"chapter": "0"}), ("book", {"feeling": "x" * 4001})):
        response = auth_client.post(
            f"/books/{book.id}/notes/{path}", data={"csrf_token": token, **data}
        )
        assert response.status_code == 400
    assert "Nothing yet" in auth_client.get("/reading").text


def test_blank_start_form_keeps_what_is_saved(auth_client: TestClient, book: Book) -> None:
    start = f"/books/{book.id}/notes/setup"
    _post(auth_client, start, question="Why?", titles="Spice\nWorms", chapter="1")
    page = _post(auth_client, start, chapter="2")  # an old Start page on another device
    assert "2. Worms" in page


def test_feeling_alone_is_enough(auth_client: TestClient, book: Book) -> None:
    assert "Loved it" in _post(auth_client, f"/books/{book.id}/notes/book", feeling="Loved it")


def test_rejected_thought_is_a_400_that_keeps_the_url(auth_client: TestClient, book: Book) -> None:
    start = f"/books/{book.id}/notes"
    _post(auth_client, f"{start}/setup", chapter="1")
    base = auth_client.get(start).url.path
    token = get_csrf(auth_client, "/more")
    for bad in ({"text": " "}, {"text": "ok", "page": "abc"}):
        response = auth_client.post(
            f"{base}/thoughts", data={"csrf_token": token, "chapter": "1", **bad}
        )
        assert response.status_code == 400 and 'role="alert"' in response.text
        assert response.headers["HX-Push-Url"] == "false"


def test_notes_are_private(
    client: TestClient, db: Session, user: User, member: User, book: Book
) -> None:
    r = _start(db, member, book)
    reading.add_thought(db, r, 1, None, "bob's secret")
    reading.finish_chapter(db, r, 1, "bob's point", "", "")
    reading.save_feeling(db, r, "bob's feeling")
    thought = db.query(Thought).one()

    login(client)  # alice, an admin
    start, base = f"/books/{book.id}/notes", f"/reading/{r.id}"
    for url in (f"/books/{book.id}", start, f"{start}/book", "/reading", "/"):
        page = client.get(url).text.replace("bob&#39;s feeling", "")  # the shared part
        assert "bob&#39;s" not in page, url
    for path in ("", "/setup", "/book", "/recap", "/chapters/1"):
        assert client.get(base + path).status_code == 404, path
    token = get_csrf(client, "/more")
    mine = _start(db, user, book)  # not even through her own notes on the same book
    for url in (
        f"{base}/thoughts/{thought.id}/delete",
        f"/reading/{mine.id}/thoughts/{thought.id}/delete",
        f"{base}/delete",
        f"{base}/book",
        f"{base}/thoughts",
        f"{base}/chapters/1",
    ):
        assert client.post(url, data={"csrf_token": token}).status_code == 404, url
    db.expire_all()
    assert db.query(Thought).count() == 1


def test_readers_see_what_others_thought(
    client: TestClient, db: Session, user: User, member: User, book: Book
) -> None:
    copy = Book(title="Dune: Deluxe Edition", authors="Frank Herbert", format=EBOOK)
    unread = Book(title="Emma", authors="Jane Austen")
    db.add_all([copy, unread])
    db.commit()
    r = _start(db, member, book)
    reading.add_thought(db, r, 1, None, "private thought")
    login(client)
    assert "What readers thought" not in client.get(f"/books/{copy.id}").text  # not finished yet

    reading.save_feeling(db, r, "<i>Slow</i>, then superb")
    for shown in (book, copy):
        page = client.get(f"/books/{shown.id}").text
        assert "<strong>bob</strong>" in page and "&lt;i&gt;Slow&lt;/i&gt;, then superb" in page
        assert "private thought" not in page and f"/reading/{r.id}" not in page
    assert "superb" not in client.get(f"/books/{unread.id}").text


def test_login_and_csrf_are_required(client: TestClient, user: User, book: Book) -> None:
    url = f"/books/{book.id}/notes"
    assert client.get(url, follow_redirects=False).status_code == 303
    login(client)
    assert client.post(f"{url}/setup", data={"chapter": "1"}).status_code == 403
