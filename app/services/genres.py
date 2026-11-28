"""Genres: the user's own short list. Keywords drive genre suggestions for looked-up books."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import UserError
from app.models import Book, Genre

# Starter list for `seed-genres`. Keywords are matched against Open Library / Google Books
# subjects (lowercase, whole words or phrases). Users can edit everything afterwards.
DEFAULT_GENRES: list[tuple[str, str]] = [
    ("Fiction", "fiction, novel, literary fiction, short stories, classics"),
    ("Mystery & Thriller", "mystery, detective, crime, thriller, suspense, espionage, murder"),
    (
        "Science Fiction",
        "science fiction, sci-fi, scifi, dystopia, dystopian, space opera, cyberpunk, time travel",
    ),
    ("Fantasy", "fantasy, magic, dragons, wizards, epic fantasy, mythology"),
    ("Romance", "romance, love stories"),
    ("Historical Fiction", "historical fiction"),
    ("Horror", "horror, ghost stories, supernatural, vampires"),
    ("Young Adult", "young adult, juvenile fiction, teen"),
    ("Children's", "children's, picture books, juvenile literature, nursery rhymes"),
    ("Comics & Graphic Novels", "comics, graphic novels, manga, cartoons"),
    ("Poetry", "poetry, poems"),
    ("Biography & Memoir", "biography, autobiography, memoir, memoirs, diaries, letters"),
    ("History", "history, historical, world war, civilization, ancient"),
    ("Science & Nature", "science, physics, biology, chemistry, astronomy, nature, mathematics"),
    ("Technology", "computers, programming, software, technology, engineering, internet"),
    ("Business & Economics", "business, economics, management, finance, investing, marketing"),
    ("Self-Help", "self-help, personal development, psychology, motivation, success"),
    ("Philosophy & Religion", "philosophy, religion, spirituality, theology, ethics, buddhism"),
    ("Politics & Society", "politics, political science, sociology, social science, law"),
    ("Travel", "travel, guidebooks, description and travel"),
    ("Cooking & Food", "cooking, cookbooks, recipes, food, baking, wine"),
    ("Art & Design", "art, design, photography, architecture, music, film"),
    ("Health & Fitness", "health, fitness, diet, nutrition, medicine, exercise"),
    ("Reference", "reference, dictionaries, encyclopedias, language, grammar"),
]


def parse_keywords(raw: str) -> list[str]:
    seen: dict[str, None] = {}
    for part in raw.replace("\n", ",").split(","):
        word = " ".join(part.split()).lower()
        if word:
            seen.setdefault(word, None)
    return list(seen)


def list_genres(db: Session) -> list[Genre]:
    return list(db.scalars(select(Genre).order_by(Genre.sort_order, Genre.name)))


def book_counts(db: Session) -> dict[int, int]:
    rows = db.execute(
        select(Book.genre_id, func.count())
        .where(Book.genre_id.is_not(None))
        .group_by(Book.genre_id)
    )
    return {genre_id: count for genre_id, count in rows if genre_id is not None}


def _clean_name(name: str) -> str:
    name = " ".join(name.split())[:100]
    if not name:
        raise UserError("Genre name is required.")
    return name


def _name_taken(db: Session, name: str, exclude_id: int | None = None) -> bool:
    query = select(Genre.id).where(func.lower(Genre.name) == name.lower())
    if exclude_id is not None:
        query = query.where(Genre.id != exclude_id)
    return db.scalar(query) is not None


def create_genre(
    db: Session, name: str, keywords: str = "", sort_order: int | None = None
) -> Genre:
    name = _clean_name(name)
    if _name_taken(db, name):
        raise UserError(f"A genre called '{name}' already exists.")
    if sort_order is None:
        sort_order = (db.scalar(select(func.max(Genre.sort_order))) or 0) + 10
    genre = Genre(name=name, keywords=", ".join(parse_keywords(keywords)), sort_order=sort_order)
    db.add(genre)
    db.commit()
    return genre


def update_genre(db: Session, genre: Genre, name: str, keywords: str, sort_order: int) -> None:
    name = _clean_name(name)
    if _name_taken(db, name, exclude_id=genre.id):
        raise UserError(f"A genre called '{name}' already exists.")
    genre.name = name
    genre.keywords = ", ".join(parse_keywords(keywords))
    genre.sort_order = sort_order
    db.commit()


def delete_genre(db: Session, genre: Genre) -> None:
    """Books in this genre are kept; their genre becomes empty (ON DELETE SET NULL)."""
    db.delete(genre)
    db.commit()


def seed_default_genres(db: Session) -> int:
    """Add any starter genres that don't exist yet. Safe to run repeatedly. Returns count added."""
    added = 0
    for index, (name, keywords) in enumerate(DEFAULT_GENRES):
        if not _name_taken(db, name):
            db.add(Genre(name=name, keywords=keywords, sort_order=(index + 1) * 10))
            added += 1
    db.commit()
    return added
