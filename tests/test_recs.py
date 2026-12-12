"""Recommendation engine: query understanding, ranking quality, constraints, explanations."""

import random
import sqlite3
from collections.abc import Sequence

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Book, BookVector, RecCandidate
from app.services.lookup import OPEN_LIBRARY_SEARCH_URL
from app.services.recs import engine, pool
from app.services.recs.embed import HashingEmbedder, Vector
from app.services.recs.index import RecIndex, build_index, work_key
from app.services.recs.query import parse
from tests.conftest import get_csrf
from tests.recs_fixtures import seed_catalogue

EMB = HashingEmbedder()


@pytest.fixture
def index(db: Session) -> RecIndex:
    seed_catalogue(db)
    return build_index(db, EMB)


def titles(recs: list[engine.Rec]) -> list[str]:
    return [r.item.title for r in recs]


# --- Query understanding -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "check"),
    [
        ("something like Dune but shorter, no romance",
         lambda q: q.like == ["dune"] and q.max_pages == 300 and q.exclude == ["romance"]),
        ("If I loved The Hobbit what should I read next?", lambda q: q.like == ["the hobbit"]),
        ("by Ursula Le Guin", lambda q: q.by_author == "ursula le guin"),
        ("funny books for a 10 year old",
         lambda q: q.audience == "middle grade" and "funny" in q.concepts),
        ("recent sci-fi under 250 pages", lambda q: q.max_pages == 250 and q.min_year is not None),
        ("dark thriller from the 90s on my shelf",
         lambda q: (q.min_year, q.max_year) == (1990, 1999) and q.owned is True),
        ("a cosy whodunit", lambda q: "cozy" in q.concepts and "whodunit" in q.concepts),
        ("classic gothic horror without vampires",
         lambda q: q.max_year == 1970 and q.exclude == ["vampires"]),
        ("books to buy about money", lambda q: q.owned is False and "money" in q.concepts),
    ],
)  # fmt: skip
def test_parse(text: str, check: object) -> None:
    assert check(parse(text))  # type: ignore[operator]


def test_work_key_ignores_subtitles_and_articles() -> None:
    assert work_key("The Hobbit: or There and Back Again", "J. R. R. Tolkien") == work_key(
        "Hobbit", "Tolkien"
    )


# --- Ranking quality -----------------------------------------------------------------------------


def test_like_dune_finds_science_fiction(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "something like Dune")
    assert [s.title for s in res.seeds] == ["Dune"]
    top = titles(res.discover[:4])
    assert (
        sum(
            t in {"Hyperion", "Foundation", "The Left Hand of Darkness", "Children of Time"}
            for t in top
        )
        >= 3
    )
    assert "Dune" not in titles(res.discover)
    assert res.understood.startswith("Books like Dune")


def test_fuzzy_reference_titles(index: RecIndex) -> None:
    seeds, unresolved = engine.resolve_seeds(index, ["name of the wind", "the hobit"])
    assert {s.title for s in seeds} == {"The Name of the Wind", "The Hobbit"} and not unresolved


def test_like_an_author_uses_their_books(index: RecIndex) -> None:
    seeds, _ = engine.resolve_seeds(index, ["ursula le guin"])
    assert all("Le Guin" in s.authors for s in seeds) and seeds


def test_cozy_mystery(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "a cozy mystery set in a village")
    assert res.discover[0].item.title == "The Murder at the Vicarage"
    assert "The Thursday Murder Club" in titles(res.owned)  # owned copy shown on your shelves


def test_stoicism_for_beginners(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "a beginner book on stoicism")
    assert set(titles(res.discover[:2])) == {"Meditations", "The Obstacle Is the Way"}


def test_hopeful_grief(index: RecIndex) -> None:
    top = titles(engine.recommend(index, EMB, "a hopeful book about grief").discover[:3])
    assert "The Year of Magical Thinking" in top or "A Man Called Ove" in top


def test_by_author_only_that_author(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "by Andy Weir")
    assert titles(res.discover) and all(r.item.first_author == "Andy Weir" for r in res.discover)


# --- Constraints --------------------------------------------------------------------------------


def test_exclusions(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "classic gothic horror without vampires")
    assert "Dracula" not in titles(res.discover)
    assert {"Frankenstein", "The Haunting of Hill House"} & set(titles(res.discover[:3]))


def test_page_limit(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "science fiction under 320 pages")
    assert res.discover and all(r.item.pages is None or r.item.pages <= 320 for r in res.discover)
    assert any("pages" in reason for r in res.discover for reason in r.reasons)


def test_recent(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "recent science fiction")
    assert res.discover and all((r.item.year or 0) >= 2020 for r in res.discover if not res.relaxed)


def test_audience(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "funny books for a 10 year old")
    assert res.discover[0].item.title in {"Diary of a Wimpy Kid", "Wonder"}


def test_audience_alone_is_a_question(index: RecIndex) -> None:
    # Nothing but the audience is left after parsing; that used to return no books at all.
    res = engine.recommend(index, EMB, "young adult novels")
    assert res.understood == "for young adult readers"
    assert "The Hunger Games" in titles(res.discover + res.owned)


@pytest.mark.parametrize(
    ("question", "subjects", "ok"),
    [
        ("books for a 10 year old", ["Middle aged men", "Dystopias"], False),
        ("books for a 10 year old", ["Middle grade fiction"], True),
        ("young adult novels", ["Young men -- Fiction"], False),
        ("young adult novels", ["Young adult fiction"], True),
        ("young adult novels", ["Young adults -- Employment"], False),
        ("young adult novels", ["Yachts", "Yale University"], False),
        ("books for a 10 year old", ["Kidnapping", "Kidneys"], False),
        ("books for a 10 year old", ["Middle school students -- Fiction"], True),
        ("books for a 6 year old", ["Kids -- Fiction"], True),
    ],
)
def test_audience_filter_needs_the_phrase(question: str, subjects: list[str], ok: bool) -> None:
    from app.services.recs.index import Item
    from app.services.recs.text import stem, words

    item = Item(
        key="c:1", owned=False, ref_id=1, title="A book", authors="", year=None, pages=None,
        isbn13=None, cover_url=None, subjects=subjects, description="",
        subject_stems={stem(w) for s in subjects for w in words(s)},
    )  # fmt: skip
    assert engine._passes(item, parse(question), relaxed=False) is ok


def test_relaxes_impossible_limits(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "space opera under 50 pages")
    assert res.relaxed and res.discover and "loosened" in res.understood


def test_owned_only(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "science fiction on my shelf")
    assert not res.discover and {"Dune", "Nineteen Eighty-Four"} <= set(titles(res.owned))


def test_at_most_two_per_author(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "science fiction", discover_limit=10)
    authors = [r.item.first_author for r in res.discover]
    assert max(authors.count(a) for a in set(authors)) <= 2


def test_every_pick_is_explained(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "something like The Hobbit")
    assert res.discover and all(r.reasons for r in res.discover)
    assert any(
        r.startswith("Like The Hobbit") or r.startswith("Similar") for r in res.discover[0].reasons
    )
    assert any(r.startswith("★") for rec in res.discover for r in rec.reasons)


def test_owned_vectors_do_not_hold_the_write_lock_while_embedding(
    db: Session, settings: Settings
) -> None:
    path = str(settings.data_dir / "library.db")

    class CheckingEmbedder(HashingEmbedder):
        calls = 0

        def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
            # Embedding is slow on a Pi; another writer (the refresh job) must get in meanwhile.
            other = sqlite3.connect(path, timeout=0)
            try:
                other.execute("BEGIN IMMEDIATE")  # raises "database is locked" if we hold it
                other.rollback()
            finally:
                other.close()
            CheckingEmbedder.calls += 1
            return super().embed_documents(texts)

    for n in range(40):  # more than one batch of 32
        db.add(Book(title=f"Book {n}", subjects="Testing"))
    db.commit()
    index = build_index(db, CheckingEmbedder(), max_new_vectors=100)
    assert CheckingEmbedder.calls >= 2 and int(index.has_vector.sum()) == 40
    assert db.query(BookVector).count() == 40


def test_book_deleted_while_embedding_does_not_break_the_build(db: Session) -> None:
    books = [Book(title=f"Book {n}", subjects="Testing") for n in range(3)]
    db.add_all(books)
    db.commit()
    gone = books[0].id

    class DeletingEmbedder(HashingEmbedder):
        def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
            # Another request deletes a book while we are embedding it.
            db.execute(delete(Book).where(Book.id == gone))
            db.commit()
            return super().embed_documents(texts)

    build_index(db, DeletingEmbedder())
    stored = {bv.book_id for bv in db.query(BookVector)}
    assert gone not in stored and len(stored) == 2


def test_keyword_only_mode_still_works(db: Session) -> None:
    seed_catalogue(db)
    index = build_index(db, None)
    res = engine.recommend(index, None, "cozy mystery village")
    assert res.discover and res.discover[0].item.title == "The Murder at the Vicarage"


def test_more_like_this_and_surprise(index: RecIndex) -> None:
    dune = next(i for i in index.items if i.title == "Dune")
    similar = engine.more_like(index, EMB, dune.key)
    assert similar.discover and similar.discover[0].item.title != "Dune"
    picks = engine.surprise(index, EMB, random.Random(1))  # noqa: S311
    assert picks.discover and all(
        r.reasons[0].startswith("Because you have") for r in picks.discover
    )


def test_owned_twin_merges_candidate(index: RecIndex) -> None:
    # The pool also has The Thursday Murder Club; it must appear once, as owned, with ratings.
    tmc = [i for i in index.items if i.title == "The Thursday Murder Club"]
    assert len(tmc) == 1 and tmc[0].owned and tmc[0].rating_count == 1200


# --- Pool -----------------------------------------------------------------------------------------


def test_doc_filtering() -> None:
    good = {
        "key": "/works/OL1W", "title": "Dune", "author_name": ["Frank Herbert"],
        "readinglog_count": 500, "language": ["eng"], "isbn": ["0441172717"], "cover_i": 7,
        "subject": ["Science fiction"],
    }  # fmt: skip
    fields = pool._doc_to_fields(good)
    assert (
        fields and fields["isbn13"] == "9780441172719" and fields["cover_url"].endswith("7-M.jpg")
    )
    assert pool._doc_to_fields({**good, "readinglog_count": 1}) is None  # too obscure
    assert pool._doc_to_fields({**good, "language": ["fre"]}) is None
    assert pool._doc_to_fields({**good, "key": "/books/OL1M"}) is None


def test_description_cleanup() -> None:
    work = {"description": {"value": "A great book.\r\n\r\n----------\r\nSee also: other"}}
    assert pool._description(work) == "A great book."
    assert pool._description({"description": "Plain ([source][1])"}) == "Plain"


def test_seed_queries_put_the_households_taste_first(db: Session) -> None:
    from app.models import Book, Genre

    # Many configured genres (more than the query cap allows with their keywords), of which
    # the household only reads one, configured last. Its genre and the shelves' subjects
    # must still be queried, ahead of empty genres and the generic starter subjects.
    for i in range(90):
        db.add(Genre(name=f"Unused {i}", keywords="alpha, beta, gamma", sort_order=i))
    money = Genre(name="Finance", keywords="money, wealth, investment", sort_order=99)
    db.add(money)
    for n in range(3):
        db.add(Book(title=f"Book {n}", authors="Morgan Housel", genre=money,
                    subjects="Personal finance, Stock market, Real estate"))  # fmt: skip
    db.commit()

    subjects, authors = pool.seed_queries(db)

    assert len(subjects) == pool.MAX_SUBJECT_QUERIES
    assert subjects[0] == "finance"
    for wanted in ("personal finance", "stock market", "real estate", "money", "wealth"):
        assert wanted in subjects
    assert subjects.index("real estate") < subjects.index("unused 0")
    assert "graphic novels" not in subjects  # starters only fill leftover room
    assert authors == ["Morgan Housel"]


def test_seed_queries_still_use_keywords_of_empty_genres(db: Session) -> None:
    from app.models import Genre

    # A fresh install: genres but no books. Their keywords must still be queried.
    db.add(Genre(name="Cosy crime", keywords="village detective, amateur sleuth", sort_order=1))
    db.commit()

    subjects, _ = pool.seed_queries(db)

    assert subjects[0] == "cosy crime"
    assert "village detective" in subjects
    assert "amateur sleuth" in subjects


@respx.mock
async def test_refresh_pool_ingests_and_embeds(app: FastAPI, db: Session) -> None:
    from app.services.lookup import make_client

    doc = {
        "key": "/works/OL9W", "title": "Hyperion", "author_name": ["Dan Simmons"],
        "readinglog_count": 900, "subject": ["Science fiction"], "first_publish_year": 1989,
    }  # fmt: skip
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(json={"docs": [doc]})
    respx.get(url__regex=r"https://openlibrary\.org/trending/.*").respond(json={"works": []})
    respx.get("https://openlibrary.org/works/OL9W.json").respond(json={"description": "Pilgrims."})
    async with make_client() as client:
        stats = await pool.refresh_pool(db, client, EMB, gap=0)
    row = db.query(RecCandidate).one()
    assert (row.title, row.description) == ("Hyperion", "Pilgrims.")
    assert row.vector is not None and stats.embedded == 1 and stats.added == 1


# --- Web ------------------------------------------------------------------------------------------


@pytest.fixture
def rec_app(app: FastAPI, db: Session) -> FastAPI:
    seed_catalogue(db)
    app.state.embedder = EMB
    return app


def test_discover_is_the_home_page(auth_client: TestClient, rec_app: FastAPI) -> None:
    page = auth_client.get("/")
    assert "What should we read next?" in page.text and "Surprise me" in page.text


def test_discover_results_full_and_partial(auth_client: TestClient, rec_app: FastAPI) -> None:
    full = auth_client.get("/?q=something+like+Dune")
    assert "<html" in full.text and "Books like Dune" in full.text and "Hyperion" in full.text
    part = auth_client.get(
        "/?q=cozy+mystery", headers={"HX-Request": "true", "HX-Target": "discover-results"}
    )
    assert "<html" not in part.text and "The Murder at the Vicarage" in part.text
    assert "On your shelves" in part.text


def test_book_page_similar_section(auth_client: TestClient, rec_app: FastAPI, db: Session) -> None:
    from app.models import Book

    dune = db.query(Book).filter_by(title="Dune").one()
    assert f"/books/{dune.id}/similar" in auth_client.get(f"/books/{dune.id}").text
    similar = auth_client.get(f"/books/{dune.id}/similar")
    assert "More like this" in similar.text


def test_surprise_endpoint(auth_client: TestClient, rec_app: FastAPI) -> None:
    assert "Because you have" in auth_client.get("/discover/surprise").text


@respx.mock
def test_search_wider(auth_client: TestClient, rec_app: FastAPI, db: Session) -> None:
    respx.get(OPEN_LIBRARY_SEARCH_URL).respond(
        json={
            "docs": [
                {
                    "key": "/works/OL77W",
                    "title": "Bread Baking Basics",
                    "author_name": ["A Baker"],
                    "readinglog_count": 80,
                    "subject": ["Sourdough", "Baking"],
                }
            ]
        }
    )
    token = get_csrf(auth_client, "/")
    page = auth_client.post(
        "/discover/wider",
        data={"q": "sourdough baking"},
        headers={"HX-Request": "true", "X-CSRF-Token": token},
    )
    assert "Bread Baking Basics" in page.text and "added 1 new" in page.text


def test_refresh_is_admin_only(client: TestClient, rec_app: FastAPI, member: object) -> None:
    from tests.conftest import login

    login(client, "bob")
    token = get_csrf(client, "/")
    assert client.post("/discover/refresh", headers={"X-CSRF-Token": token}).status_code == 403


def test_library_moved(auth_client: TestClient, rec_app: FastAPI) -> None:
    page = auth_client.get("/library")
    assert "Dune" in page.text and 'action="/library"' in page.text


# --- Regression tests for code-review fixes ---------------------------------------------------


@pytest.mark.parametrize(
    ("text", "owned"),
    [
        ("a thriller not in my library", False),
        ("something new to me", False),
        ("books i own", True),
    ],
)
def test_ownership_phrases(text: str, owned: bool) -> None:
    q = parse(text)
    assert q.owned is owned and not q.exclude and q.min_year is None


def test_like_title_by_author(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "something like Dune by Frank Herbert")
    assert [s.title for s in res.seeds] == ["Dune"]


def test_owned_picks_keep_limits_when_pool_is_thin(index: RecIndex) -> None:
    res = engine.recommend(index, EMB, "a short mystery under 100 pages")
    assert all((r.item.pages or 0) <= 100 for r in res.owned)


def test_empty_htmx_question_returns_fragment(auth_client: TestClient, rec_app: FastAPI) -> None:
    page = auth_client.get("/?q=", headers={"HX-Request": "true", "HX-Target": "discover-results"})
    assert "<html" not in page.text
    assert "New on your shelves" in page.text  # clearing the question brings the home rows back


def test_refresh_runs_once(auth_client: TestClient, rec_app: FastAPI) -> None:
    rec_app.state.rec_refreshing = True  # a refresh is already running
    token = get_csrf(auth_client, "/")
    response = auth_client.post("/discover/refresh", headers={"X-CSRF-Token": token})
    assert response.status_code in (204, 409)
    assert rec_app.state.rec_refreshing is True


def test_empty_library_does_not_crash(db: Session) -> None:
    empty = build_index(db, EMB)
    assert engine.recommend(empty, EMB, "anything good").discover == []
    assert engine.surprise(empty, EMB, random.Random(1)).discover == []  # noqa: S311


def test_home_page_rows(auth_client: TestClient, rec_app: FastAPI) -> None:
    page = auth_client.get("/")
    assert "New on your shelves" in page.text and "Browse by genre" in page.text
    assert "Picked for you" in page.text  # the fixture pool has candidates
    assert 'class="ask-go"' in page.text
