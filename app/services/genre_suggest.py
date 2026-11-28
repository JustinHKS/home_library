"""Suggest one of the user's genres from messy Open Library / Google Books subjects.

Subjects look like "English science fiction", "Fiction, dystopian", "FICTION CLASSICS",
"Translations into urdu". Each genre has keywords. The scoring:

1. Normalise subjects and keywords (lowercase, punctuation → spaces).
2. For each subject, find every genre keyword it contains as whole words (a trailing "s" or
   "es" is allowed, so "dystopia" matches "Dystopias"). The subject votes once, for the
   genre with the *longest* matching keyword ("English science fiction" counts for
   "science fiction", not "fiction"). Between equally long keywords, a specific one beats
   a generic one ("Juvenile fantasy fiction" counts for "fantasy", not "fiction").
3. A vote is worth 1. A *generic* keyword, one that appears inside another genre's keyword
   ("fiction" inside "science fiction"), is worth a quarter: dozens of "Fiction, general"
   subjects shouldn't outvote a handful of "Science fiction" ones.
4. The genre with the highest total wins; ties go to the genre listed first.

It's a heuristic: the user confirms or changes the suggestion with one tap.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache

from app.models import Genre

_PUNCT = re.compile(r"[^\w\s]+")


def _normalize(text: str) -> str:
    return " ".join(_PUNCT.sub(" ", text.lower()).split())


@lru_cache(maxsize=1024)
def _keyword_pattern(keyword: str) -> re.Pattern[str]:
    words = keyword.split()
    body = r"\s+".join(re.escape(w) for w in words)
    return re.compile(rf"\b{body}(?:e?s)?\b")


GENERIC_WEIGHT = 0.25


@dataclass(frozen=True)
class Suggestion:
    genre: Genre
    score: float


def rank_genres(subjects: Iterable[str], genres: Sequence[Genre]) -> list[Suggestion]:
    """All genres with a non-zero score, best first."""
    keywords: list[tuple[str, int]] = []  # (normalised keyword, genre index)
    for index, genre in enumerate(genres):
        for kw in genre.keywords.split(","):
            if norm := _normalize(kw):
                keywords.append((norm, index))

    generic = {
        kw
        for kw, index in keywords
        if any(
            other != kw and i != index and _keyword_pattern(kw).search(other)
            for other, i in keywords
        )
    }

    scores = [0.0] * len(genres)
    for subject in subjects:
        text = _normalize(subject)
        if not text:
            continue
        # Rank matches by (more words, not generic); keep the first genre on a full tie.
        best: tuple[tuple[int, bool], int, str] | None = None
        for kw, index in keywords:
            if _keyword_pattern(kw).search(text):
                rank = (len(kw.split()), kw not in generic)
                if best is None or rank > best[0]:
                    best = (rank, index, kw)
        if best is not None:
            _, index, kw = best
            scores[index] += GENERIC_WEIGHT if kw in generic else 1.0

    ranked = [(score, -i) for i, score in enumerate(scores) if score > 0]
    ranked.sort(reverse=True)
    return [Suggestion(genres[-neg_i], score) for score, neg_i in ranked]


def suggest_genre(subjects: Iterable[str], genres: Sequence[Genre]) -> Genre | None:
    ranked = rank_genres(subjects, genres)
    return ranked[0].genre if ranked else None
