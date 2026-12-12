"""Rank books for a reading request and explain each pick.

Pipeline for a question:
1. Parse it (query.py) into reference books/authors, themes, constraints and free text.
2. Resolve "like X" to items in the index (fuzzy title match, then author match).
3. Score every item on four signals and blend them:
     semantic  - embedding similarity to the question (or to the reference books)   50%
     keywords  - BM25 over title/authors/subjects/description, themes expanded        25%
     subjects  - overlap with the themes / the reference books' subjects              15%
     prior     - quality and popularity (Bayesian-averaged rating, reader count)     10%
   (Without embeddings the weights shift to keywords/subjects.)
4. Apply hard constraints (exclusions, length, era, audience, owned or not); if that leaves
   too few books, loosen the soft ones and say so.
5. Pick a varied list with MMR (max marginal relevance) and at most two books per author.
6. Explain every pick in a few words, the way a bookseller would.
"""

import difflib
import math
import random
import re
from dataclasses import dataclass, field, replace

import numpy as np

from app.services.recs.embed import Embedder, Vector
from app.services.recs.index import Item, RecIndex
from app.services.recs.query import Query, describe, parse
from app.services.recs.text import STOPWORDS, pretty_subject, stem, tokens, words

OWNED_LIMIT = 6
DISCOVER_LIMIT = 10
# A pick must be reasonably close to the best match to be shown: an empty section beats a
# wrong one, and a thin list makes the UI offer a live Open Library search instead. Relative
# cut-offs work whatever the score scale (real model, keyword-only mode, tests).
OWNED_RELATIVE, OWNED_FLOOR = 0.45, 0.30
DISCOVER_RELATIVE, DISCOVER_FLOOR = 0.55, 0.25
MIN_RESULTS_BEFORE_RELAXING = 3
WEAK_SCORE = 0.38
AUDIENCE_TERMS = {
    "children": {"juvenil", "children", "picture", "kid", "preschool", "bedtime"},
    "middle grade": {"juvenil", "children", "kid"},
    "young adult": {"teen", "ya", "adolescen"},
}
# Matched as phrases in the subject text: the bare words would also let in "Middle aged men"
# or "Young men -- Fiction", which are adult books.
# Whole words, so "Young adults -- Employment" (sociology) stays out of "young adult".
AUDIENCE_PHRASES = {
    "middle grade": re.compile(r"\bmiddle[- ](?:grade|schools?)\b"),
    "young adult": re.compile(r"\byoung[- ]adult\b(?!s)"),
}
# What to rank by when the audience is the whole question ("books for a 6 year old"): the
# kind of book written for them, not the bare word ("children" also matches parenting books).
AUDIENCE_QUERY = {
    "children": "children's picture books and stories",
    "middle grade": "middle grade fiction",
    "young adult": "young adult fiction",
}


@dataclass
class Rec:
    item: Item
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass
class Results:
    query: Query
    understood: str
    owned: list[Rec] = field(default_factory=list)
    discover: list[Rec] = field(default_factory=list)
    seeds: list[Item] = field(default_factory=list)
    relaxed: bool = False
    pool_size: int = 0

    @property
    def weak(self) -> bool:
        """Few or poor matches: the UI offers to search Open Library live."""
        top = self.discover[0].score if self.discover else 0.0
        return len(self.discover) < MIN_RESULTS_BEFORE_RELAXING or top < WEAK_SCORE


# --- Resolving "like X" -------------------------------------------------------------------------


def _title_words(text: str) -> list[str]:
    return [w for w in words(text) if w not in STOPWORDS and w not in ("the", "a", "an")]


def _title_match(ref: str, item: Item) -> float:
    ref_words, title_words = set(_title_words(ref)), set(_title_words(item.title.split(":")[0]))
    if not ref_words or not title_words:
        return 0.0
    overlap = len(ref_words & title_words) / len(ref_words | title_words)
    ratio = difflib.SequenceMatcher(
        None, " ".join(sorted(ref_words)), " ".join(sorted(title_words))
    ).ratio()
    return max(overlap, ratio * 0.95)


def resolve_seeds(index: RecIndex, refs: list[str]) -> tuple[list[Item], list[str]]:
    """Map reference phrases to items. Returns (seeds, refs we couldn't place)."""
    seeds: list[Item] = []
    unresolved: list[str] = []
    for ref in refs:
        best, best_score = None, 0.0
        # "Dune by Frank Herbert": also try the title alone, checking the author matches.
        title_part, _, author_part = ref.partition(" by ")
        author_stems = {stem(w) for w in words(author_part) if w not in STOPWORDS}
        for item in index.items:
            score = _title_match(ref, item)
            if author_part and (not author_stems or author_stems <= item.author_stems):
                score = max(score, _title_match(title_part, item))
            if score > best_score or (score == best_score and best and item.readers > best.readers):
                best, best_score = item, score
        if best is not None and best_score >= 0.62:
            seeds.append(best)
            continue
        ref_stems = {stem(w) for w in words(ref) if w not in STOPWORDS}
        by_author = [i for i in index.items if ref_stems and ref_stems <= i.author_stems]
        if by_author:  # "like Ursula Le Guin": use their best-known books as references
            by_author.sort(key=lambda i: (i.owned, i.readers), reverse=True)
            seeds.extend(by_author[:3])
        else:
            unresolved.append(ref)
    return list({s.key: s for s in seeds}.values()), unresolved


# --- Scoring ------------------------------------------------------------------------------------


def _rescale(sem: np.ndarray) -> np.ndarray:
    # bge cosine similarities for relevant books sit around 0.55-0.8; unrelated ~0.3-0.45.
    return np.clip((sem - 0.4) / 0.35, 0.0, 1.0)


def _prior(item: Item) -> float:
    if item.rating_count or item.readers:
        bayes = ((item.rating_avg or 0) * item.rating_count + 3.8 * 20) / (item.rating_count + 20)
        quality = min(max((bayes - 3.0) / 1.8, 0.0), 1.0)
        reach = min(math.log10(1 + item.readers) / 4.0, 1.0)
        return 0.5 * quality + 0.5 * reach
    return 0.35  # owned books without stats: neutral


def _passes(item: Item, q: Query, relaxed: bool) -> bool:
    if q.owned is not None and item.owned != q.owned:
        return False
    for term in q.exclude:
        term_stems = {stem(w) for w in words(term)}
        if term_stems and (
            term_stems <= item.subject_stems or term_stems <= {stem(w) for w in words(item.title)}
        ):
            return False
    if q.audience:  # never loosened: a 10-year-old shouldn't be offered adult books
        wanted = AUDIENCE_TERMS[q.audience]
        phrase = AUDIENCE_PHRASES.get(q.audience)
        if not (
            # Short words must match whole ("kid" is not "kidnapping", "ya" is not "yacht").
            any(
                any(s == w if len(w) <= 3 else s.startswith(w) for w in wanted)
                for s in item.subject_stems
            )
            or (phrase is not None and any(phrase.search(s.lower()) for s in item.subjects))
        ):
            return False
    if relaxed:
        return True
    if q.max_pages and item.pages and item.pages > q.max_pages:
        return False
    if q.min_pages and item.pages and item.pages < q.min_pages:
        return False
    if q.min_year and item.year and item.year < q.min_year:
        return False
    return not (q.max_year and item.year and item.year > q.max_year)


def _similarity(index: RecIndex, a: int, b: int) -> float:
    if index.has_vector[a] and index.has_vector[b]:
        return float(index.vectors[a] @ index.vectors[b])
    sa, sb = index.items[a].subject_stems, index.items[b].subject_stems
    return len(sa & sb) / math.sqrt(len(sa) * len(sb)) if sa and sb else 0.0


def _mmr(
    index: RecIndex,
    ranked: list[tuple[int, float]],
    limit: int,
    per_author: int | None,
    lam: float = 0.75,
    capped: set[str] | None = None,
) -> list[tuple[int, float]]:
    chosen: list[tuple[int, float]] = []
    authors: dict[str, int] = {}
    pool = ranked[: limit * 6]
    while pool and len(chosen) < limit:
        best_i, best_val = 0, -1e9
        for i, (row, score) in enumerate(pool):
            redundancy = max((_similarity(index, row, c) for c, _ in chosen), default=0.0)
            value = lam * score - (1 - lam) * redundancy
            if value > best_val:
                best_i, best_val = i, value
        row, score = pool.pop(best_i)
        author = index.items[row].first_author.lower()
        limit_for_author = 1 if capped and author in capped else per_author
        if limit_for_author is not None and author and authors.get(author, 0) >= limit_for_author:
            continue
        authors[author] = authors.get(author, 0) + 1
        chosen.append((row, score))
    return chosen


# --- Explanations --------------------------------------------------------------------------------


def _shared_subjects(
    item: Item, stems: set[str], idf: dict[str, float], limit: int = 3
) -> list[str]:
    """The item's most distinctive subjects overlapping `stems` (for explanations)."""
    scored: list[tuple[float, str]] = []
    for subject in item.subjects:
        overlap = {stem(w) for w in words(subject)} & stems
        weight = max((idf.get(t, 0.0) for t in overlap), default=0.0)
        if weight >= 1.0:  # skip generic overlaps such as "fiction"
            scored.append((weight, pretty_subject(subject)))
    picked: list[str] = []
    for _, nice in sorted(scored, key=lambda t: t[0], reverse=True):
        if nice.lower() not in (p.lower() for p in picked) and len(nice) <= 40:
            picked.append(nice)
        if len(picked) == limit:
            break
    return picked


def _reasons(
    item: Item,
    q: Query,
    seeds: list[Item],
    theme_stems: set[str],
    sem: float,
    idf: dict[str, float],
) -> list[str]:
    reasons: list[str] = []
    if seeds:
        seed = max(seeds, key=lambda s: len(s.subject_stems & item.subject_stems))
        shared = _shared_subjects(item, seed.subject_stems, idf)
        if seed.first_author and seed.first_author.lower() == item.first_author.lower():
            reasons.append(f"Also by {item.first_author}")
        elif shared:
            reasons.append(f"Like {seed.title.split(':')[0]}: " + ", ".join(shared).lower())
        else:
            reasons.append(f"Similar in feel to {seed.title.split(':')[0]}")
    elif q.by_author:
        reasons.append(f"By {item.first_author}")
    else:
        shared = _shared_subjects(item, theme_stems, idf)
        if shared:
            reasons.append(", ".join(shared))
        elif sem >= 0.5:
            reasons.append("Close to what you described")
    if (q.max_pages or q.min_pages) and item.pages:
        reasons.append(f"{item.pages} pages")
    if (q.min_year or q.max_year) and item.year:
        reasons.append(f"Published {item.year}")
    if not item.owned:
        if item.rating_count >= 5 and item.rating_avg:
            readers = f" · {item.readers / 1000:.1f}k readers" if item.readers >= 1000 else ""
            reasons.append(f"★ {item.rating_avg:.1f}{readers}")
        elif item.readers >= 100:
            reasons.append(f"{item.readers:,} readers on Open Library")
    return reasons[:3]


# --- Public API ---------------------------------------------------------------------------------


def _rank(
    index: RecIndex, q: Query, seeds: list[Item], qvec: Vector | None, relaxed: bool
) -> tuple[list[tuple[int, float, float, bool]], set[str]]:
    n = len(index.items)
    if n == 0:  # empty library and pool: nothing to rank
        return [], set()
    seed_keys = {s.key for s in seeds}
    seed_works = {s.work for s in seeds}
    seed_subjects: set[str] = set().union(*(s.subject_stems for s in seeds)) if seeds else set()

    theme_tokens = tokens(q.text) + tokens(" ".join(q.expansions)) + tokens(" ".join(q.concepts))
    theme_stems = set(theme_tokens)
    lex_tokens = list(theme_tokens)
    if seeds:  # the reference books' most distinctive subjects become keywords too
        informative = sorted(seed_subjects, key=lambda t: index.idf.get(t, 0), reverse=True)
        lex_tokens += [t for t in informative if index.idf.get(t, 0) > 1.0][:12]
    lex = index.bm25(lex_tokens)
    lex = lex / lex.max() if lex.max() > 0 else lex

    use_sem = qvec is not None and index.has_vector.any()
    sem = _rescale(index.vectors @ qvec) if use_sem and qvec is not None else np.zeros(n)
    sem = np.where(index.has_vector, sem, 0.0)

    target = theme_stems | seed_subjects
    idf = index.idf
    # Normalise against the few most distinctive target terms, not the whole (long) set.
    target_weight = max(sum(sorted((idf.get(t, 0.0) for t in target), reverse=True)[:6]), 1.0)
    author_stems = {stem(w) for w in words(q.by_author)} if q.by_author else set()

    # (row, score, semantic similarity, topical evidence: shared subject/keyword/reference)
    scored: list[tuple[int, float, float, bool]] = []
    for row, item in enumerate(index.items):
        if item.key in seed_keys or item.work in seed_works:
            continue
        if author_stems and not author_stems <= item.author_stems:
            continue
        if not _passes(item, q, relaxed):
            continue
        # Subject overlap weighted by how distinctive each shared term is (idf): sharing
        # "hobbits" means far more than sharing "fiction".
        shared = item.subject_stems & target
        subj = min(sum(idf.get(t, 0.0) for t in shared) / target_weight, 1.0) if target else 0.0
        prior = _prior(item)
        if use_sem and index.has_vector[row]:
            score = 0.50 * sem[row] + 0.25 * lex[row] + 0.15 * subj + 0.10 * prior
        else:
            score = 0.60 * lex[row] + 0.28 * subj + 0.12 * prior
        if author_stems:
            score += 0.3  # they asked for this author
        relevant = sem[row] > 0.15 or lex[row] > 0.05 or subj > 0.05 or bool(author_stems)
        if (q.max_pages or q.min_pages) and not item.pages:
            score -= 0.05  # unknown length: rank below books we know fit
        if relevant and score > 0.12:
            # A shared *subject* (or the requested author), not a stray keyword: "magic
            # system" must not put Kahneman's "two systems" on the fantasy shelf.
            evidence = subj > 0.15 or bool(author_stems)
            scored.append((row, float(score), float(sem[row]), evidence))
    scored.sort(key=lambda t: t[1], reverse=True)
    return scored, theme_stems


def recommend(
    index: RecIndex,
    embedder: Embedder | None,
    question: str = "",
    *,
    seeds: list[Item] | None = None,
    owned_limit: int = OWNED_LIMIT,
    discover_limit: int = DISCOVER_LIMIT,
) -> Results:
    q = parse(question)
    unresolved: list[str] = []
    if seeds is None:
        seeds, unresolved = resolve_seeds(index, q.like)
        if q.like and q.text:  # "like X and Y": Y may be a second title
            extra, _ = resolve_seeds(index, [q.text])
            if extra:
                seeds += [s for s in extra if s.key not in {x.key for x in seeds}]
                q.text = ""
    if unresolved:  # couldn't find the reference: search for it by meaning instead
        q.text = " ".join([q.text, *unresolved]).strip()
    understood_q = q
    if q.audience and not (q.text or q.concepts or seeds):
        # "young adult novels", "books for a 6 year old": the audience is the whole question,
        # so rank by it (the audience filter still applies) instead of returning nothing.
        q = replace(q, text=AUDIENCE_QUERY[q.audience])

    qvec: Vector | None = None
    if embedder is not None:
        seed_rows = [i for i, it in enumerate(index.items) if it.key in {s.key for s in seeds}]
        seed_vecs = [index.vectors[r] for r in seed_rows if index.has_vector[r]]
        # Embed the user's own words. The lexicon's expansions ("gentle", "comfort" for
        # "cozy") help keyword/subject matching, but would drag the meaning off-topic here.
        text = q.text or " ".join(q.concepts)
        text_vec = embedder.embed_query(text) if text else None
        if seed_vecs:
            centroid = np.mean(seed_vecs, axis=0)
            combined = centroid if text_vec is None else 0.65 * centroid + 0.35 * text_vec
            qvec = (combined / (np.linalg.norm(combined) or 1.0)).astype(np.float32)
        else:
            qvec = text_vec

    strict, theme_stems = _rank(index, q, seeds, qvec, relaxed=False)
    ranked = strict
    relaxed = False
    has_soft_limits = bool(q.max_pages or q.min_pages or q.min_year or q.max_year)
    if (
        has_soft_limits
        and sum(1 for r in ranked if not index.items[r[0]].owned) < MIN_RESULTS_BEFORE_RELAXING
    ):
        # Too few books to find: loosen the limits for those only. Owned picks keep the
        # strict limits (a thin pool must not let a 900-page book through "short").
        ranked, theme_stems = _rank(index, q, seeds, qvec, relaxed=True)
        relaxed = True

    sem_by_row = {row: s for row, _, s, _ in ranked}
    top = ranked[0][1] if ranked else 0.0
    owned_cut = max(OWNED_FLOOR, OWNED_RELATIVE * top)
    found_cut = max(DISCOVER_FLOOR, DISCOVER_RELATIVE * top)
    # Your own books need real topical evidence, not just a vague similarity in meaning.
    owned_rows = [
        (r, s) for r, s, _, ev in strict if index.items[r].owned and s >= owned_cut and ev
    ]
    found_rows = [(r, s) for r, s, _, _ in ranked if not index.items[r].owned and s >= found_cut]
    per_author = None if q.by_author else 2
    seed_authors = {s.first_author.lower() for s in seeds if s.first_author}

    def build(rows: list[tuple[int, float]]) -> list[Rec]:
        return [
            Rec(
                index.items[r],
                s,
                _reasons(index.items[r], q, seeds, theme_stems, sem_by_row.get(r, 0.0), index.idf),
            )
            for r, s in rows
        ]

    return Results(
        query=q,
        understood=describe(understood_q, [s.title.split(":")[0] for s in seeds], relaxed),
        owned=build(_mmr(index, owned_rows, owned_limit, per_author)),
        # Readers asking "like Dune" mostly know the rest of Herbert: show at most one more.
        discover=build(_mmr(index, found_rows, discover_limit, per_author, capped=seed_authors)),
        seeds=seeds,
        relaxed=relaxed,
        pool_size=sum(1 for i in index.items if not i.owned),
    )


def more_like(index: RecIndex, embedder: Embedder | None, key: str, limit: int = 6) -> Results:
    seed = next((i for i in index.items if i.key == key), None)
    if seed is None:
        return Results(query=parse(""), understood="")
    return recommend(index, embedder, "", seeds=[seed], owned_limit=limit, discover_limit=limit)


def surprise(
    index: RecIndex, embedder: Embedder | None, rng: random.Random | None = None
) -> Results:
    """Picks based on a few random owned books from different genres."""
    rng = rng or random.Random()  # noqa: S311 (not security-sensitive)
    owned = [i for i in index.items if i.owned]
    if not owned:
        return recommend(index, embedder, "acclaimed well loved books")
    rng.shuffle(owned)
    seeds: list[Item] = []
    genres: set[str | None] = set()
    for item in owned:
        if item.genre not in genres or len(owned) < 6:
            seeds.append(item)
            genres.add(item.genre)
        if len(seeds) == 3:
            break
    picks: list[Rec] = []
    seen: set[str] = set()
    for seed in seeds:
        res = recommend(index, embedder, "", seeds=[seed], owned_limit=0, discover_limit=4)
        for rec in res.discover:
            if rec.item.key not in seen:
                seen.add(rec.item.key)
                rec.reasons = [f"Because you have {seed.title.split(':')[0]}", *rec.reasons[1:]]
                picks.append(rec)
                break
        for rec in res.discover[1:3]:
            if rec.item.key not in seen and len(picks) < DISCOVER_LIMIT:
                seen.add(rec.item.key)
                rec.reasons = [f"Because you have {seed.title.split(':')[0]}", *rec.reasons[1:]]
                picks.append(rec)
    return Results(
        query=parse(""),
        understood="Picked for you, based on " + ", ".join(s.title.split(":")[0] for s in seeds),
        discover=picks,
        seeds=seeds,
        pool_size=sum(1 for i in index.items if not i.owned),
    )
