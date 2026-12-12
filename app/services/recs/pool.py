"""Build and refresh the candidate pool (books the household might want next).

Runs every couple of weeks (cron → `python -m app.cli refresh-recommendations`). Sources,
all from Open Library (free, no key):
- trending books (monthly and yearly),
- each of the household's genres (their keywords) and the most common subjects on the shelves,
- other books by authors already owned.
For the most-read candidates we also fetch the work's description (one request each, rate
limited), then embed every candidate whose text changed.

Questions are answered from this table only; nothing here runs at question time except the
optional live "search wider" (`live_search`).
"""

import asyncio
import logging
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import Book, Genre, RecCandidate, utcnow
from app.services.isbn import to_isbn13
from app.services.lookup import OPEN_LIBRARY_SEARCH_URL, SEARCH_FIELDS
from app.services.recs.embed import Embedder, to_bytes
from app.services.recs.index import embedding_text, text_hash
from app.services.recs.text import clean_subjects, pretty_subject

logger = logging.getLogger(__name__)

TRENDING_URLS = (
    "https://openlibrary.org/trending/monthly.json",
    "https://openlibrary.org/trending/yearly.json",
)
WORKS_URL = "https://openlibrary.org{key}.json"
PER_SUBJECT = 40
PER_AUTHOR = 12
MAX_SUBJECT_QUERIES = 90
MAX_AUTHOR_QUERIES = 40
MAX_DESCRIPTIONS = 800
MIN_POPULARITY = 15  # readers or ratings; filters out obscure/garbage records
STALE_AFTER = timedelta(days=120)
REQUEST_GAP = 0.35  # seconds between Open Library requests (~3/s, within their guidance)

# Broad subjects so a fresh install (empty shelves) still gets a sensible pool.
STARTER_SUBJECTS = [
    "fiction", "literary fiction", "mystery", "thriller", "science fiction", "fantasy",
    "romance", "historical fiction", "horror", "young adult fiction", "biography", "history",
    "popular science", "self-help", "philosophy", "psychology", "business", "humor",
    "graphic novels", "poetry", "travel", "cooking", "nature", "classics",
    "cozy mystery", "psychological thriller", "space opera", "dystopian fiction", "epic fantasy",
    "romantic comedy", "true crime", "memoir", "grief", "stoicism", "personal finance",
    "productivity", "mental health", "climate change", "artificial intelligence",
    "middle grade fiction", "picture books", "short stories", "literary fiction",
]  # fmt: skip


@dataclass
class RefreshStats:
    queries: int = 0
    seen: int = 0
    added: int = 0
    updated: int = 0
    described: int = 0
    embedded: int = 0
    removed: int = 0


class _Polite:
    """Serialise Open Library requests with a small gap (they ask clients to be gentle)."""

    def __init__(self, client: httpx.AsyncClient, gap: float = REQUEST_GAP) -> None:
        self.client = client
        self.gap = gap
        self._lock = asyncio.Lock()

    async def get_json(self, url: str, params: dict[str, str] | None = None) -> Any:
        async with self._lock:
            try:
                response = await self.client.get(url, params=params, timeout=20.0)
                response.raise_for_status()
                return response.json()
            except (httpx.HTTPError, ValueError) as exc:
                logger.info("Open Library request failed (%s): %r", url, exc)
                return None
            finally:
                await asyncio.sleep(self.gap)


def _doc_to_fields(doc: dict[str, Any]) -> dict[str, Any] | None:
    key, title = doc.get("key"), doc.get("title")
    if not key or not title or not str(key).startswith("/works/"):
        return None
    languages = doc.get("language") or []
    if languages and "eng" not in languages:
        return None  # the household reads in English; keep the pool focused
    readers = int(doc.get("readinglog_count") or 0)
    ratings = int(doc.get("ratings_count") or 0)
    if readers + ratings < MIN_POPULARITY:
        return None
    if not re.search(r"[A-Za-z]", title):
        return None  # titles in non-Latin scripts: likely not an English edition
    isbn = next((i for i in (to_isbn13(x) for x in doc.get("isbn", [])[:40]) if i), None)
    title = title + (f": {doc['subtitle']}" if doc.get("subtitle") else "")
    cover = (
        f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-M.jpg"
        if doc.get("cover_i")
        else None
    )
    subjects = clean_subjects([s for s in doc.get("subject", []) if 2 < len(s) < 60])[:40]
    return {
        "work_key": key,
        "title": title[:500],
        "authors": ", ".join(doc.get("author_name", [])[:4])[:500],
        "year": doc.get("first_publish_year")
        if isinstance(doc.get("first_publish_year"), int)
        else None,
        "pages": doc.get("number_of_pages_median")
        if isinstance(doc.get("number_of_pages_median"), int)
        else None,
        "isbn13": isbn,
        "cover_url": cover,
        "subjects": ", ".join(subjects)[:4000],
        "rating_avg": float(doc["ratings_average"]) if doc.get("ratings_average") else None,
        "rating_count": ratings,
        "readers": readers,
    }


def upsert(db: Session, fields: dict[str, Any]) -> tuple[RecCandidate, bool]:
    row = db.scalar(select(RecCandidate).where(RecCandidate.work_key == fields["work_key"]))
    created = row is None
    if row is None:
        row = RecCandidate(work_key=fields["work_key"], title=fields["title"])
        db.add(row)
    for name, value in fields.items():
        if name == "subjects" and not value and row.subjects:
            continue  # keep richer subjects from an earlier fetch
        setattr(row, name, value)
    row.fetched_at = utcnow()
    return row, created


def seed_queries(db: Session) -> tuple[list[str], list[str]]:
    """(subject queries, author names) derived from the household's genres and shelves.

    Queries are capped, so their order is the household's taste: genres that hold books
    (most-owned first), then the commonest subjects on the shelves, then those genres'
    keywords. Empty genres and the generic starter subjects only fill what room is left,
    which keeps a fresh install useful without crowding out what the household reads.
    """
    owned: Counter[int] = Counter()
    for genre_id, n in db.execute(
        select(Book.genre_id, func.count())
        .where(Book.genre_id.is_not(None))
        .group_by(Book.genre_id)
    ):
        if genre_id is not None:
            owned[genre_id] = n
    genres = sorted(
        db.scalars(select(Genre).order_by(Genre.sort_order)), key=lambda g: -owned[g.id]
    )  # stable: ties keep the configured order
    used = [g for g in genres if owned[g.id]]
    counts: Counter[str] = Counter()
    authors: Counter[str] = Counter()
    for subj, auth in db.execute(select(Book.subjects, Book.authors)):
        for s in (subj or "").split(","):
            nice = pretty_subject(s.strip()).lower()
            if 3 <= len(nice) <= 40 and not nice.startswith(
                ("translations", "reading level", "nyt:", "award:")
            ):
                counts[nice] += 1
        if auth:
            authors[auth.split(",")[0].strip()] += 1
    subjects = [g.name for g in used]
    subjects += [s for s, _ in counts.most_common(30)]
    subjects += [k.strip() for g in used for k in g.keywords.split(",")[:3] if k.strip()]
    unused = [g for g in genres if not owned[g.id]]
    subjects += [g.name for g in unused]
    subjects += [k.strip() for g in unused for k in g.keywords.split(",")[:3] if k.strip()]
    subjects += STARTER_SUBJECTS
    unique = list(dict.fromkeys(s.lower() for s in subjects if s))[:MAX_SUBJECT_QUERIES]
    return unique, [a for a, _ in authors.most_common(MAX_AUTHOR_QUERIES) if a]


async def _search(api: _Polite, q: str, sort: str, limit: int) -> list[dict[str, Any]]:
    data = await api.get_json(
        OPEN_LIBRARY_SEARCH_URL,
        {"q": q, "sort": sort, "limit": str(limit), "fields": SEARCH_FIELDS},
    )
    return list(data.get("docs", [])) if isinstance(data, dict) else []


async def _trending(api: _Polite) -> list[str]:
    keys: list[str] = []
    for url in TRENDING_URLS:
        data = await api.get_json(url)
        if isinstance(data, dict):
            keys += [w.get("key") for w in data.get("works", []) if w.get("key")]
    return keys


def _description(work: Any) -> str:
    if not isinstance(work, dict):
        return ""
    desc = work.get("description")
    if isinstance(desc, dict):
        desc = desc.get("value")
    text = str(desc or "")
    # Strip Open Library's markdown-ish "([source][1])" footers and links.
    text = text.split("----------")[0].split("([source]")[0]
    return " ".join(text.split())[:3000]


def embed_pending(
    db: Session, embedder: Embedder, progress: Callable[[str], None] | None = None
) -> int:
    """Embed candidates whose text changed (or that were embedded with another model)."""
    done = 0
    rows = list(db.scalars(select(RecCandidate)))
    todo = []
    for row in rows:
        text = embedding_text(row.title, row.authors, row.subjects, row.description)
        digest = text_hash(text)
        if row.vector is None or row.text_hash != digest or row.vector_model != embedder.name:
            todo.append((row, text, digest))
    if todo:
        # Drop the outdated vectors first, so a cached index (which keys on the number of
        # vectors) notices both the removal and the re-embedding below.
        for row, _, _ in todo:
            row.vector = None
        db.commit()
    for start in range(0, len(todo), 64):
        batch = todo[start : start + 64]
        for (row, _, digest), vec in zip(
            batch, embedder.embed_documents([t for _, t, _ in batch]), strict=True
        ):
            row.vector, row.text_hash, row.vector_model = to_bytes(vec), digest, embedder.name
        db.commit()
        done += len(batch)
        if progress:
            progress(f"embedded {done}/{len(todo)}")
    return done


async def refresh_pool(
    db: Session,
    client: httpx.AsyncClient,
    embedder: Embedder | None,
    *,
    descriptions: bool = True,
    progress: Callable[[str], None] | None = None,
    gap: float = REQUEST_GAP,
) -> RefreshStats:
    stats = RefreshStats()
    api = _Polite(client, gap)
    say = progress or (lambda _msg: None)
    subjects, authors = seed_queries(db)

    async def ingest(docs: list[dict[str, Any]]) -> None:
        for doc in docs:
            fields = _doc_to_fields(doc)
            if fields is None:
                continue
            stats.seen += 1
            _, created = upsert(db, fields)
            stats.added += created
            stats.updated += not created
        db.commit()

    for i, subject in enumerate(subjects, 1):
        await ingest(await _search(api, f'subject:"{subject}"', "rating", PER_SUBJECT))
        stats.queries += 1
        say(f"subjects {i}/{len(subjects)} · {stats.seen} books")
    for i, author in enumerate(authors, 1):
        await ingest(await _search(api, f'author:"{author}"', "readinglog", PER_AUTHOR))
        stats.queries += 1
        say(f"authors {i}/{len(authors)}")
    trending = await _trending(api)
    for start in range(0, len(trending), 50):
        keys = " OR ".join(k.split("/")[-1] for k in trending[start : start + 50])
        await ingest(await _search(api, f"key:({keys})", "readinglog", 50))
        stats.queries += 1
    say(f"trending done · {stats.seen} books")

    if descriptions:
        missing = list(
            db.scalars(
                select(RecCandidate)
                .where(RecCandidate.description == "")
                .order_by(RecCandidate.readers.desc())
                .limit(MAX_DESCRIPTIONS)
            )
        )
        for i, row in enumerate(missing, 1):
            work = await api.get_json(WORKS_URL.format(key=row.work_key))
            text = _description(work)
            if text:
                row.description = text
                row.fetched_at = utcnow()  # so a cached index picks up the new text
                stats.described += 1
            if isinstance(work, dict) and not row.subjects and work.get("subjects"):
                row.subjects = ", ".join(work["subjects"][:40])
            if i % 25 == 0:
                db.commit()
                say(f"descriptions {i}/{len(missing)}")
        db.commit()

    cutoff = utcnow() - STALE_AFTER
    result = db.execute(delete(RecCandidate).where(RecCandidate.fetched_at < cutoff))
    stats.removed = int(getattr(result, "rowcount", 0) or 0)
    db.commit()

    if embedder is not None:
        # CPU-bound (minutes on a Pi): run it in a thread so the web app stays responsive.
        stats.embedded = await asyncio.to_thread(embed_pending, db, embedder, say)
    return stats


async def live_search(
    db: Session, client: httpx.AsyncClient, embedder: Embedder | None, text: str
) -> int:
    """'Search wider': pull Open Library results for a question into the pool, embed them."""
    api = _Polite(client, gap=0.0)
    docs = await _search(api, text, "relevance", 30)
    added = 0
    for doc in docs:
        fields = _doc_to_fields(doc)
        if fields is None:
            continue
        _, created = upsert(db, fields)
        added += created
    db.commit()
    if embedder is not None:
        await asyncio.to_thread(embed_pending, db, embedder)
    return added
