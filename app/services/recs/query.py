"""Understand a free-text reading request, without an LLM.

"something like Dune but shorter, no romance" →
    Query(like=["dune"], max_pages=300, exclude=["romance"], ...)

Rules handle the patterns people actually type: a reference book or author ("like X",
"similar to X", "fans of X", "by X"), length, era, audience, mood/theme words (via the
concept lexicon), exclusions, and whether they mean books they own or books to find.
Whatever is left is free text for keyword and semantic matching.
"""

import re
from dataclasses import dataclass, field
from datetime import date

from app.services.recs.text import concept_terms, normalize

SHORT_PAGES = 300
LONG_PAGES = 450


@dataclass
class Query:
    raw: str
    like: list[str] = field(default_factory=list)  # titles/authors to resemble
    by_author: str | None = None
    concepts: list[str] = field(default_factory=list)  # matched mood/theme words
    expansions: list[str] = field(default_factory=list)  # catalogue terms they imply
    exclude: list[str] = field(default_factory=list)
    min_pages: int | None = None
    max_pages: int | None = None
    min_year: int | None = None
    max_year: int | None = None
    audience: str | None = None  # "children", "middle grade", "young adult"
    owned: bool | None = None  # True: only my books, False: only books to find
    text: str = ""  # what's left for keyword/semantic search

    @property
    def is_empty(self) -> bool:
        return not (self.like or self.by_author or self.text or self.concepts)


_LIKE = re.compile(
    r"\b(?:similar to|(?:books? |something |stuff )?like|in the (?:style|vein) of|reminds? me of|"
    r"fans? of|if i (?:liked|loved|enjoyed)|more like|same vibes? as|comparable to)\s+"
    r"(?P<ref>.+?)(?=\s*(?:[,;.?!]|\bbut\b|\band\b|\bwith\b|\bwithout\b|\bthat\b|\bwhich\b|\bfor\b|"
    r"\bunder\b|\bnot\b|\bno\b|\bshorter\b|\blonger\b|\bfrom\b|\bset\b|\bwhat\b|\bwhere\b|"
    r"\bshould\b|\bplease\b|\bany\b|\bcan\b|\bthen\b|$))"
)
_BY = re.compile(
    r"\b(?:by|from author|written by|author)\s+(?P<author>[a-z][a-z .'\-]{2,60}?)"
    r"(?=\s*(?:,|;|\bbut\b|\bthat\b|\bwith\b|$))"
)
_EXCLUDE = re.compile(
    r"\b(?:not|no|without|except|avoid|nothing|minus)\s+(?:too\s+)?(?P<term>[a-z][a-z\- ]{2,30}?)"
    r"(?=\s*(?:,|;|\.|\bbut\b|\band\b|\bplease\b|$))"
)
_PAGES_UNDER = re.compile(
    r"\b(?:under|less than|fewer than|below|max(?:imum)?)\s+(\d{2,4})\s*pages?\b"
)
_PAGES_OVER = re.compile(r"\b(?:over|more than|at least)\s+(\d{2,4})\s*pages?\b")
_DECADE = re.compile(r"\b(?:from |in |during )?the\s+(?:(19|20)?(\d)0)'?s\b")
_AFTER = re.compile(r"\b(?:after|since|newer than|post)\s+((?:19|20)\d\d)\b")
_BEFORE = re.compile(r"\b(?:before|older than|pre)\s+((?:19|20)\d\d)\b")
_AGE = re.compile(r"\b(\d{1,2})[\s-]*(?:year|yr)s?[\s-]*old\b")

_SHORT = re.compile(
    r"\b(?:short|shorter|quick|novella|brief|slim|light read|one sitting|weekend read)\b"
)
_LONG = re.compile(r"\b(?:long|longer|doorstop(?:per)?|chunky|big|epic length|immersive)\b")
_RECENT = re.compile(
    r"\b(?:recent|new|newer|latest|modern|contemporary|this year|last year|just (?:came )?out)\b"
)
_CLASSIC = re.compile(r"\b(?:classic|classics|old|older|timeless)\b")
_KIDS = re.compile(
    r"\b(?:kids?|children'?s?|child|bedtime|picture books?|my (?:son|daughter|nephew|niece))\b"
)
_YA = re.compile(r"\b(?:ya|teens?|teenagers?|young adult|high school)\b")
_OWNED = re.compile(
    r"\b(?:i (?:own|have)|on (?:my|our) shel(?:f|ves)|in (?:my|our) (?:library|collection)|"
    r"that we have|already have)\b"
)
_NOT_OWNED = re.compile(
    r"\b(?:to buy|don'?t (?:have|own)|new to me|haven'?t got|not in (?:my|our) library)\b"
)
_FILLER = re.compile(
    r"\b(?:i(?:'m| am)? (?:looking for|in the mood for|want(?: to read)?|need|feel like)|"
    r"can you|could you|please|recommend(?: me)?|suggest(?: me)?|give me|any|some|a good|"
    r"what should i read|what to read( next)?|something|books?|novels?|reads?|for me|next)\b"
)


# Joining words left over once the patterns above have been removed.
_CONNECTIVES = frozenset(
    [
        "a",
        "an",
        "the",
        "but",
        "and",
        "or",
        "for",
        "to",
        "of",
        "on",
        "in",
        "at",
        "about",
        "with",
        "that",
        "which",
        "who",
        "set",
        "into",
        "than",
        "is",
        "are",
        "it",
        "its",
        "i",
        "me",
        "my",
        "we",
        "our",
        "what",
        "should",
        "would",
        "could",
        "do",
        "does",
    ]
)


def parse(raw: str) -> Query:
    q = Query(raw=raw.strip()[:300])
    text = " " + normalize(q.raw) + " "
    removed: list[str] = []

    def take(pattern: re.Pattern[str]) -> list[re.Match[str]]:
        nonlocal text
        found = list(pattern.finditer(text))
        for m in found:
            removed.append(m.group(0))
        text = pattern.sub(" ", text)
        return found

    for m in take(_PAGES_UNDER):
        q.max_pages = int(m.group(1))
    for m in take(_PAGES_OVER):
        q.min_pages = int(m.group(1))
    this_year = date.today().year
    for m in take(_DECADE):
        century = m.group(1) or ("20" if m.group(2) in "012" else "19")
        start = int(f"{century}{m.group(2)}0")
        q.min_year, q.max_year = start, start + 9
    for m in take(_AFTER):
        q.min_year = int(m.group(1))
    for m in take(_BEFORE):
        q.max_year = int(m.group(1))
    for m in take(_AGE):
        age = int(m.group(1))
        q.audience = "children" if age <= 8 else "middle grade" if age <= 12 else "young adult"

    # Before exclusions and "new": "not in my library" and "new to me" are about ownership.
    if take(_NOT_OWNED):
        q.owned = False
    if take(_OWNED):
        q.owned = True if q.owned is None else q.owned

    for m in take(_EXCLUDE):
        term = m.group("term").strip()
        if term not in ("too long", "long", "short", "more"):
            q.exclude.append(term)
    for m in take(_LIKE):
        ref = m.group("ref").strip(" .!?")
        if ref:
            q.like.append(ref)
    for m in take(_BY):
        q.by_author = m.group("author").strip(" .")

    if take(_SHORT):
        q.max_pages = q.max_pages or SHORT_PAGES
    if take(_LONG):
        q.min_pages = q.min_pages or LONG_PAGES
    if take(_RECENT) and q.min_year is None:
        q.min_year = this_year - 5
    if (found := take(_CLASSIC)) and q.max_year is None:
        q.max_year = 1970
        q.expansions.append("classics")
        _ = found
    if take(_KIDS):
        q.audience = q.audience or "children"
    if take(_YA):
        q.audience = q.audience or "young adult"

    keys, expansions = concept_terms(q.raw)
    q.concepts = keys
    q.expansions = list(dict.fromkeys(q.expansions + expansions))

    text = _FILLER.sub(" ", text)
    kept = [w for w in re.sub(r"[^a-z0-9' \-]", " ", text).split() if w not in _CONNECTIVES]
    q.text = " ".join(kept)
    return q


def describe(q: Query, seed_titles: list[str], relaxed: bool = False) -> str:
    """One line saying what we understood, e.g. "Books like Dune · under 300 pages"."""
    parts: list[str] = []
    if seed_titles:
        parts.append("Books like " + " and ".join(seed_titles[:2]))
    if q.by_author:
        parts.append(f"by {q.by_author.title()}")
    if q.text:
        parts.append(f"“{q.text}”")
    elif q.concepts:
        parts.append(" & ".join(q.concepts[:3]))
    if q.audience:
        parts.append(f"for {q.audience} readers" if q.audience != "children" else "for children")
    if q.max_pages:
        parts.append(f"under {q.max_pages} pages")
    if q.min_pages:
        parts.append(f"over {q.min_pages} pages")
    if q.min_year and q.max_year:
        parts.append(f"from {q.min_year} to {q.max_year}")
    elif q.min_year:
        parts.append(f"since {q.min_year}")
    elif q.max_year:
        parts.append(f"before {q.max_year}")
    if q.exclude:
        parts.append("no " + ", ".join(q.exclude))
    if q.owned is True:
        parts.append("from your shelves")
    elif q.owned is False:
        parts.append("that you don't have yet")
    line = " · ".join(parts) or "Recommendations"
    if relaxed:
        line += " (few exact matches, so some limits were loosened)"
    return line
