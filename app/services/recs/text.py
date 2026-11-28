"""Text normalisation for recommendations: tokens, a light stemmer and a concept lexicon.

The lexicon bridges how people *ask* for books ("cosy", "page-turner", "something funny")
and how catalogues *describe* them ("Cozy mystery", "Suspense", "Humor"). Expanding a
question with these terms is a big part of answering it well without an LLM.
"""

import re
import unicodedata
from functools import lru_cache

_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")

STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "book",
        "books",
        "but",
        "by",
        "can",
        "for",
        "from",
        "get",
        "give",
        "has",
        "have",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "please",
        "read",
        "reading",
        "recommend",
        "recommendation",
        "recommendations",
        "some",
        "something",
        "suggest",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "this",
        "to",
        "want",
        "was",
        "we",
        "what",
        "which",
        "who",
        "will",
        "with",
        "would",
        "you",
        "your",
        "like",
        "good",
        "great",
        "best",
        "any",
        "about",
        "anything",
        "novel",
        "novels",
        "looking",
        "find",
        "show",
        "me",
        "one",
        "ones",
        "kind",
        "sort",
        "type",
        "story",
        "stories",
    ]
)

# Regular spelling variants, mapped to one form before stemming.
_SPELLING = {
    "cosy": "cozy",
    "humour": "humor",
    "colour": "color",
    "favourite": "favorite",
    "scifi": "sci-fi",
    "whodunnit": "whodunit",
    "grey": "gray",
    "theatre": "theater",
}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.replace("\u2019", "'")  # curly apostrophe


_SUFFIXES = (
    ("ies", "y"), ("ives", "ife"), ("sses", "ss"), ("ness", ""), ("ings", ""), ("ing", ""),
    ("ers", "er"), ("ed", ""), ("es", "e"), ("s", ""),
)  # fmt: skip


@lru_cache(maxsize=50_000)
def stem(word: str) -> str:
    """A small, predictable suffix stripper (good enough for matching subjects)."""
    word = _SPELLING.get(word, word)
    for suffix, keep in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)] + keep
            break
    return word


def words(text: str) -> list[str]:
    return [_SPELLING.get(w, w) for w in _WORD.findall(normalize(text))]


def tokens(text: str, drop_stopwords: bool = True) -> list[str]:
    return [stem(w) for w in words(text) if not (drop_stopwords and w in STOPWORDS)]


# Mood / theme words → catalogue-style terms. Keys are matched as whole words or phrases in
# the question; values are appended to the search (and shown as what we understood).
CONCEPTS: dict[str, list[str]] = {
    "cozy": ["cozy mystery", "amateur sleuth", "village", "small town"],
    "comforting": ["comfort", "gentle", "friendship", "heartwarming"],
    "heartwarming": ["heartwarming", "friendship", "family", "hope"],
    "feel good": ["heartwarming", "uplifting", "humor", "friendship"],
    "feel-good": ["heartwarming", "uplifting", "humor", "friendship"],
    "uplifting": ["uplifting", "hope", "inspirational"],
    "hopeful": ["hope", "uplifting", "resilience"],
    "funny": ["humor", "comedy", "satire", "humorous"],
    "hilarious": ["humor", "comedy", "satire"],
    "light": ["humor", "lighthearted", "fun"],
    "lighthearted": ["humor", "lighthearted", "fun"],
    "dark": ["dark", "noir", "psychological", "crime"],
    "twisty": ["psychological thriller", "suspense", "twist"],
    "page-turner": ["thriller", "suspense"],
    "page turner": ["thriller", "suspense"],
    "gripping": ["thriller", "suspense"],
    "thrilling": ["thriller", "suspense", "adventure"],
    "scary": ["horror", "ghost", "supernatural"],
    "spooky": ["horror", "ghost", "supernatural", "gothic"],
    "creepy": ["horror", "gothic", "supernatural"],
    "romantic": ["romance", "love"],
    "sad": ["grief", "loss", "tragedy"],
    "tearjerker": ["grief", "loss", "tragedy", "love"],
    "mind-bending": ["philosophical", "speculative", "time travel", "reality"],
    "mind bending": ["philosophical", "speculative", "time travel", "reality"],
    "thought-provoking": ["philosophical", "ethics", "society"],
    "thought provoking": ["philosophical", "ethics", "society"],
    "epic": ["epic", "saga", "quest"],
    "whodunit": ["detective", "mystery", "murder"],
    "sci-fi": ["science fiction"],
    "space": ["space", "science fiction", "space opera"],
    "dystopian": ["dystopia", "totalitarianism", "science fiction"],
    "magic": ["magic", "fantasy", "wizards"],
    "dragons": ["dragons", "fantasy"],
    "detective": ["detective", "mystery", "crime"],
    "historical": ["historical fiction", "history"],
    "true crime": ["true crime", "crime", "murder"],
    "self help": ["self-help", "personal development", "psychology"],
    "self-help": ["self-help", "personal development", "psychology"],
    "productivity": ["productivity", "habits", "time management", "self-help"],
    "stoicism": ["stoicism", "stoics", "philosophy", "marcus aurelius"],
    "money": ["finance", "investing", "economics", "personal finance"],
    "startup": ["entrepreneurship", "business", "startups"],
    "adventure": ["adventure", "quest", "journey"],
    "coming of age": ["coming of age", "bildungsroman", "young adult"],
    "war": ["war", "military", "world war"],
    "moving": ["emotional", "poignant", "inspiring"],
    "memoir": ["memoir", "autobiography", "biography"],
    "grief": ["grief", "loss", "bereavement", "death"],
    "beginner": ["introduction", "beginners", "guide"],
    "romcom": ["romantic comedy", "romance", "humor"],
}


def concept_terms(question: str) -> tuple[list[str], list[str]]:
    """(matched concept keys, expansion terms) for a question."""
    text = " " + " ".join(words(question)) + " "
    raw = " " + normalize(question) + " "
    keys, terms = [], []
    for key, expansion in CONCEPTS.items():
        needle = f" {key} "
        if needle in text or needle in raw:
            keys.append(key)
            terms.extend(expansion)
    return keys, list(dict.fromkeys(terms))


_TAG_PREFIX = re.compile(r"^([a-z_]+):\s*(.*)$", re.IGNORECASE)
_KEEP_PREFIXES = {"genre", "subject"}
_JUNK_SUBJECTS = re.compile(
    r"^(accessible book|protected daisy|in library|lending library|large type books|"
    r"open library staff picks|reading level|overdrive|new york times (reviewed|bestseller)|"
    r"translations into|specimens|long now manual|fiction, general|general|"
    r"internet archive wishlist|nyt|award|serie|series|place|person|time)\b",
    re.IGNORECASE,
)


def clean_subjects(subjects: list[str]) -> list[str]:
    """Drop catalogue bookkeeping ("nyt:…", "award:…", "Accessible book") and unwrap
    "genre:science fiction" → "science fiction"."""
    cleaned: list[str] = []
    for raw in subjects:
        s = raw.strip()
        if m := _TAG_PREFIX.match(s):
            if m.group(1).lower() not in _KEEP_PREFIXES:
                continue
            s = m.group(2).replace("_", " ").strip()
        if not s or _JUNK_SUBJECTS.match(s) or len(s) > 60:
            continue
        cleaned.append(s)
    return list(dict.fromkeys(cleaned))


def pretty_subject(subject: str) -> str:
    """'FICTION / Science Fiction / General' → 'Science fiction' (for explanations)."""
    part = subject.split("/")[-2 if subject.rstrip().endswith("General") and "/" in subject else -1]
    part = re.sub(r"\s*\(.*?\)\s*", " ", part).strip(" ,.-")
    return part[:1].upper() + part[1:].lower() if part else subject
