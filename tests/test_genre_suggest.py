import json
from pathlib import Path

import pytest

from app.models import Genre
from app.services.genre_suggest import rank_genres, suggest_genre
from app.services.genres import DEFAULT_GENRES

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def starter() -> list[Genre]:
    return [Genre(name=n, keywords=k, sort_order=i) for i, (n, k) in enumerate(DEFAULT_GENRES)]


def _subjects(isbn: str) -> list[str]:
    data = json.loads((FIXTURES / f"openlibrary_{isbn}.json").read_text())
    return [s["name"] for s in data[f"ISBN:{isbn}"]["subjects"]]


@pytest.mark.parametrize(
    ("isbn", "expected"),
    [
        ("9780141036144", "Science Fiction"),  # Nineteen Eighty-Four
        ("9780441172719", "Science Fiction"),  # Dune
        ("9780547928227", "Fantasy"),  # The Hobbit
    ],
)
def test_real_open_library_subjects(starter: list[Genre], isbn: str, expected: str) -> None:
    genre = suggest_genre(_subjects(isbn), starter)
    assert genre is not None and genre.name == expected


@pytest.mark.parametrize(
    ("subjects", "expected"),
    [
        (["Detective and mystery stories", "Fiction"], "Mystery & Thriller"),
        (["Cookery, Italian", "Recipes"], "Cooking & Food"),
        (["Fiction", "Psychological fiction", "Classics"], "Fiction"),
        (["Biography & Autobiography / Personal Memoirs"], "Biography & Memoir"),
        (["Dystopias"], "Science Fiction"),  # plural of keyword "dystopia"
    ],
)
def test_suggestions(starter: list[Genre], subjects: list[str], expected: str) -> None:
    genre = suggest_genre(subjects, starter)
    assert genre is not None and genre.name == expected


def test_no_match(starter: list[Genre]) -> None:
    assert suggest_genre(["Translations into urdu", "Accessible book"], starter) is None
    assert suggest_genre([], starter) is None
    assert suggest_genre(["Fiction"], []) is None


def test_whole_words_only() -> None:
    genres = [Genre(name="Art", keywords="art")]
    assert suggest_genre(["Party games"], genres) is None  # "art" inside "Party"
    assert suggest_genre(["Arts and crafts"], genres) is not None


def test_ties_go_to_first_genre() -> None:
    genres = [Genre(name="A", keywords="sea"), Genre(name="B", keywords="ships")]
    ranked = rank_genres(["sea", "ships"], genres)
    assert [s.genre.name for s in ranked] == ["A", "B"]


def test_user_keywords_drive_suggestions() -> None:
    genres = [
        Genre(name="Cosy", keywords="cozy mystery, village life"),
        Genre(name="Other", keywords=""),
    ]
    genre = suggest_genre(["English village life", "Fiction"], genres)
    assert genre is not None and genre.name == "Cosy"
