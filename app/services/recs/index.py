"""The in-memory search index behind recommendations: owned books + the candidate pool.

Built from the database (a few thousand items: milliseconds to build, a few MB of RAM) and
cached until the books or the pool change. Holds:
- one `Item` per book (owned books first; candidates the user already owns are merged into
  the owned copy so they never appear twice),
- a BM25 keyword index with field weights (title and subjects count more than description),
- a matrix of embeddings for semantic similarity (rows aligned with items; zero row = none).
"""

import hashlib
import logging
import math
import threading
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.models import Book, BookVector, RecCandidate
from app.services.recs.embed import Embedder, Vector, from_bytes, to_bytes
from app.services.recs.text import clean_subjects, normalize, stem, tokens, words

logger = logging.getLogger(__name__)

MAX_NEW_VECTORS_PER_BUILD = 200  # keep page loads fast; the refresh job embeds the rest
FIELD_WEIGHTS = {"title": 3, "authors": 2, "subjects": 2, "genre": 2, "description": 1}


def embedding_text(title: str, authors: str, subjects: str, description: str) -> str:
    """The text we embed for a book (same recipe for owned books and candidates)."""
    subject_list = ", ".join([s.strip() for s in subjects.split(",") if s.strip()][:15])
    parts = [title, f"by {authors}" if authors else "", subject_list, description[:900]]
    return ". ".join(p for p in parts if p)


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def work_key(title: str, authors: str) -> str:
    """Identity across editions: normalised title (no subtitle) + first author's surname."""
    main_title = normalize(title).split(":")[0].split(" (")[0]
    t = " ".join(w for w in words(main_title) if w not in ("the", "a", "an"))
    first = words(authors.split(",")[0])[-1:] if authors else []
    return f"{t}|{first[0] if first else ''}"


@dataclass
class Item:
    key: str  # "b:12" (owned) or "c:345" (candidate)
    owned: bool
    ref_id: int
    title: str
    authors: str
    year: int | None
    pages: int | None
    isbn13: str | None
    cover_url: str | None
    subjects: list[str]
    description: str
    genre: str | None = None
    location: str | None = None  # shelf label or "eBook" for owned books
    rating_avg: float | None = None
    rating_count: int = 0
    readers: int = 0
    work: str = ""
    subject_stems: set[str] = field(default_factory=set)
    author_stems: set[str] = field(default_factory=set)
    title_norm: str = ""
    ol_key: str | None = None  # Open Library work key for candidates, e.g. "/works/OL1W"

    @property
    def first_author(self) -> str:
        return self.authors.split(",")[0].strip()


@dataclass
class RecIndex:
    items: list[Item]
    vectors: Vector  # shape (n, dims); all-zero rows have no embedding
    has_vector: np.ndarray
    embedder_name: str | None
    # BM25
    doc_tf: list[Counter[str]]
    doc_len: np.ndarray
    avg_len: float
    idf: dict[str, float]

    def bm25(self, query_tokens: list[str], k1: float = 1.4, b: float = 0.75) -> np.ndarray:
        scores = np.zeros(len(self.items), dtype=np.float32)
        terms = [t for t in dict.fromkeys(query_tokens) if t in self.idf]
        if not terms:
            return scores
        norm = k1 * (1 - b + b * self.doc_len / max(self.avg_len, 1.0))
        for i, tf in enumerate(self.doc_tf):
            s = 0.0
            for t in terms:
                f = tf.get(t)
                if f:
                    s += self.idf[t] * f * (k1 + 1) / (f + norm[i])
            scores[i] = s
        return scores


def _subjects(raw: str) -> list[str]:
    return clean_subjects([s.strip() for s in raw.split(",") if s.strip()])


def _doc_tokens(item: Item) -> Counter[str]:
    tf: Counter[str] = Counter()
    for name, text in (
        ("title", item.title),
        ("authors", item.authors),
        ("subjects", " ".join(item.subjects)),
        ("genre", item.genre or ""),
        ("description", item.description),
    ):
        for tok in tokens(text):
            tf[tok] += FIELD_WEIGHTS[name]
    return tf


def _owned_items(db: Session) -> list[Item]:
    books = db.scalars(select(Book).options(joinedload(Book.genre), joinedload(Book.location)))
    items = []
    for b in books:
        cover = f"/covers/{b.id}.jpg?v={int(b.updated_at.timestamp())}" if b.cover_path else None
        location = "eBook" if b.is_ebook else (b.location.label if b.location else None)
        items.append(
            Item(
                key=f"b:{b.id}",
                owned=True,
                ref_id=b.id,
                title=b.title,
                authors=b.authors,
                year=b.year,
                pages=b.pages,
                isbn13=b.isbn13,
                cover_url=cover,
                subjects=_subjects(b.subjects),
                description=b.description,
                genre=b.genre.name if b.genre else None,
                location=location,
            )
        )
    return items


def _candidate_items(db: Session) -> list[tuple[Item, bytes | None, str | None]]:
    rows = db.scalars(select(RecCandidate))
    return [
        (
            Item(
                key=f"c:{c.id}",
                owned=False,
                ref_id=c.id,
                title=c.title,
                authors=c.authors,
                year=c.year,
                pages=c.pages,
                isbn13=c.isbn13,
                cover_url=c.cover_url,
                subjects=_subjects(c.subjects),
                description=c.description,
                rating_avg=c.rating_avg,
                rating_count=c.rating_count,
                readers=c.readers,
                ol_key=c.work_key,
            ),
            c.vector,
            c.vector_model,
        )
        for c in rows
    ]


def _sync_owned_vectors(
    db: Session, items: list[Item], embedder: Embedder, limit: int
) -> dict[int, Vector]:
    """Load owned-book vectors, embedding up to `limit` new or changed books."""
    stored = {bv.book_id: bv for bv in db.scalars(select(BookVector))}
    vectors: dict[int, Vector] = {}
    todo: list[tuple[Item, str, str]] = []
    for item in items:
        text = embedding_text(item.title, item.authors, ", ".join(item.subjects), item.description)
        digest = text_hash(text)
        row = stored.get(item.ref_id)
        if row and row.model == embedder.name and row.text_hash == digest:
            vectors[item.ref_id] = from_bytes(row.vector)
        else:
            todo.append((item, text, digest))
    # Embed everything first, then write in one short transaction. Merging batch by batch
    # held SQLite's write lock for the whole (slow, on a Pi) embedding run, so a page load
    # could make the refresh job fail with "database is locked", and vice versa.
    todo = todo[:limit]
    fresh: list[tuple[Item, str, Vector]] = []
    for start in range(0, len(todo), 32):
        batch = todo[start : start + 32]
        vecs = embedder.embed_documents([t for _, t, _ in batch])
        fresh += [(item, digest, vec) for (item, _, digest), vec in zip(batch, vecs, strict=True)]
    for item, _, vec in fresh:
        vectors[item.ref_id] = vec
    if not fresh:
        return vectors
    # Other writers now get in while we embed, so a book may have been deleted meanwhile
    # (its vector would break the foreign key). Stored vectors are only a cache: if saving
    # fails, keep the in-memory ones and let the next build try again.
    alive = set(db.scalars(select(Book.id).where(Book.id.in_([i.ref_id for i, _, _ in fresh]))))
    try:
        for item, digest, vec in fresh:
            if item.ref_id in alive:
                db.merge(
                    BookVector(
                        book_id=item.ref_id,
                        model=embedder.name,
                        text_hash=digest,
                        vector=to_bytes(vec),
                    )
                )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Could not store book vectors: %r", exc)
    return vectors


def build_index(
    db: Session, embedder: Embedder | None, max_new_vectors: int = MAX_NEW_VECTORS_PER_BUILD
) -> RecIndex:
    owned = _owned_items(db)

    # Merge candidates the user already owns into the owned item: their ratings help ranking
    # and explanations, and their subjects/description fill gaps in hand-entered books. This
    # happens *before* embedding, so a bare "Dune by Frank Herbert" gets a rich vector.
    by_isbn = {i.isbn13: i for i in owned if i.isbn13}
    for i in owned:
        i.work = work_key(i.title, i.authors)
    by_work = {i.work: i for i in owned}
    candidates: list[tuple[Item, bytes | None, str | None]] = []
    seen_works = set(by_work)
    for cand, raw_vec, model in _candidate_items(db):
        cand.work = work_key(cand.title, cand.authors)
        twin = by_isbn.get(cand.isbn13 or "") or by_work.get(cand.work)
        if twin is not None:
            twin.rating_avg = twin.rating_avg or cand.rating_avg
            twin.rating_count = max(twin.rating_count, cand.rating_count)
            twin.readers = max(twin.readers, cand.readers)
            if not twin.subjects:
                twin.subjects = cand.subjects
            if not twin.description:
                twin.description = cand.description
            continue
        if cand.work in seen_works:  # another edition of a candidate we already have
            continue
        seen_works.add(cand.work)
        candidates.append((cand, raw_vec, model))

    owned_vectors = _sync_owned_vectors(db, owned, embedder, max_new_vectors) if embedder else {}
    items: list[Item] = list(owned)
    vectors: list[Vector | None] = [owned_vectors.get(i.ref_id) for i in owned]
    for cand, raw_vec, model in candidates:
        items.append(cand)
        usable = raw_vec is not None and embedder is not None and model == embedder.name
        vectors.append(from_bytes(raw_vec) if usable and raw_vec is not None else None)

    for item in items:
        item.subject_stems = {stem(w) for s in item.subjects for w in words(s)} | (
            {stem(w) for w in words(item.genre)} if item.genre else set()
        )
        item.author_stems = {stem(w) for w in words(item.authors)}
        item.title_norm = " ".join(words(item.title))

    dims = embedder.dims if embedder else 1
    matrix = np.zeros((len(items), dims), dtype=np.float32)
    has_vector = np.zeros(len(items), dtype=bool)
    for row, vec in enumerate(vectors):
        if vec is not None and vec.shape[0] == dims:
            matrix[row] = vec
            has_vector[row] = True

    doc_tf = [_doc_tokens(i) for i in items]
    doc_len = np.array([sum(tf.values()) for tf in doc_tf], dtype=np.float32)
    df: Counter[str] = Counter()
    for tf in doc_tf:
        df.update(tf.keys())
    n = max(len(items), 1)
    idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
    return RecIndex(
        items=items, vectors=matrix, has_vector=has_vector,
        embedder_name=embedder.name if embedder else None, doc_tf=doc_tf, doc_len=doc_len,
        avg_len=float(doc_len.mean()) if len(items) else 0.0, idf=idf,
    )  # fmt: skip


def index_signature(db: Session) -> tuple[object, ...]:
    """Changes whenever books, owned-book vectors or the candidate pool change."""
    books = db.execute(select(func.count(Book.id), func.max(Book.updated_at))).one()
    # Candidate vectors are counted too: the refresh job (often another process) embeds rows
    # after ingesting them, and embed_pending clears a vector before replacing it, so every
    # (re-)embedding pass changes this count. min/max model catch a model switch.
    cands = db.execute(
        select(
            func.count(RecCandidate.id),
            func.max(RecCandidate.fetched_at),
            func.count(RecCandidate.vector),
            func.min(RecCandidate.vector_model),
            func.max(RecCandidate.vector_model),
        )
    ).one()
    vecs = db.scalar(select(func.count(BookVector.book_id)))
    return (*books, *cands, vecs)


class IndexCache:
    """Process-wide cache of the index, rebuilt when the signature changes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._signature: tuple[object, ...] | None = None
        self._index: RecIndex | None = None

    def get(self, db: Session, embedder: Embedder | None) -> RecIndex:
        with self._lock:
            signature = (*index_signature(db), embedder.name if embedder else None)
            if self._index is None or signature != self._signature:
                self._index = build_index(db, embedder)
                # Building may have stored new vectors, which changes the signature.
                self._signature = (*index_signature(db), embedder.name if embedder else None)
            return self._index

    def clear(self) -> None:
        with self._lock:
            self._index = None
