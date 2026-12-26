"""Reading notes: thoughts caught mid-chapter, what the reader recalled at the end of each
chapter, and how they felt about the whole book. Only that last one is shared with other users.
Notes belong to one user, and to the book they read rather than to a copy of it in the
catalogue (see `Reading`).
"""

import re

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, joinedload

from app.errors import UserError
from app.models import Book, ChapterNote, Reading, Thought, User, utcnow

MAX_TEXT = 4000
MAX_CHAPTERS = 200
MAX_CHAPTER = 999
MAX_PAGE = 9999


def _text(raw: str) -> str:
    """Tidy but never cut: silently losing the end of a note is worse than an error."""
    text = raw.replace("\r\n", "\n").strip()
    if len(text) > MAX_TEXT:
        raise UserError(f"That's too long: keep it under {MAX_TEXT} characters.")
    return text


def _chapter(number: int | None) -> int:
    if number is None or not 1 <= number <= MAX_CHAPTER:
        raise UserError(f"Chapter must be a number from 1 to {MAX_CHAPTER}.")
    return number


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def same_book(title_a: str, authors_a: str, title_b: str, authors_b: str) -> bool:
    """Whether two catalogue entries are copies of one book: same first author, and the same
    title, allowing for one of them leaving out the subtitle. Two *different* subtitles are
    different books (a series: "The Lord of the Rings: The Two Towers")."""
    if _words(authors_a.split(",")[0]) != _words(authors_b.split(",")[0]):
        return False
    a, b = _words(title_a), _words(title_b)
    return a == b or a == _words(title_b.split(":")[0]) or b == _words(title_a.split(":")[0])


def get_reading(db: Session, user: User, reading_id: int) -> Reading | None:
    return db.scalar(select(Reading).where(Reading.id == reading_id, Reading.user_id == user.id))


def find_reading(db: Session, user: User, book: Book) -> Reading | None:
    """The user's notes on this book, whichever copy of it they started them from."""
    readings = my_readings(db, user)
    return next((r for r in readings if r.book_id == book.id), None) or next(
        (r for r in readings if same_book(r.title, r.authors, book.title, book.authors)), None
    )


def my_readings(db: Session, user: User) -> list[Reading]:
    """The user's books with notes: unfinished ones first, then the latest touched."""
    return list(
        db.scalars(
            select(Reading)
            .where(Reading.user_id == user.id)
            .options(joinedload(Reading.book))
            .order_by(Reading.feeling != "", Reading.updated_at.desc())
        )
    )


def opinions(db: Session, book: Book) -> list[Reading]:
    """What each user who finished this book (any copy of it) thought, latest first.
    Show only `user` and `feeling`: the rest of a Reading is private to its owner."""
    finished = db.scalars(
        select(Reading)
        .where(Reading.feeling != "")
        .options(joinedload(Reading.user))
        .order_by(Reading.updated_at.desc())
    )
    return [
        r
        for r in finished
        if r.book_id == book.id or same_book(r.title, r.authors, book.title, book.authors)
    ]


def start(db: Session, user: User, book: Book) -> Reading:
    """The user's notes on this book, created if need be. The caller commits."""
    found = find_reading(db, user, book)
    if found is None:
        # Do nothing on conflict: they tapped twice, and the first tap has just created it.
        db.execute(
            insert(Reading)
            .values(user_id=user.id, book_id=book.id, title=book.title, authors=book.authors)
            .on_conflict_do_nothing(index_elements=["user_id", "book_id"])
        )
        found = find_reading(db, user, book)
        assert found is not None  # noqa: S101
    return found


def save_setup(
    db: Session, reading: Reading, question: str, titles: str, chapter: int | None
) -> None:
    lines = [" ".join(line.split()) for line in titles.splitlines()]
    lines = [line for line in lines if line]
    if len(lines) > MAX_CHAPTERS or any(len(line) > 300 for line in lines):
        raise UserError(f"Use up to {MAX_CHAPTERS} chapters, one short title per line.")
    reading.question, reading.chapter = _text(question), _chapter(chapter)
    reading.chapter_titles = "\n".join(lines)
    db.commit()


def save_feeling(db: Session, reading: Reading, feeling: str) -> None:
    """How they felt about the whole book, for every user to see. No other notes needed."""
    reading.feeling = _text(feeling)
    db.commit()


def set_chapter(db: Session, reading: Reading, number: int | None) -> None:
    reading.chapter = _chapter(number)
    db.commit()


def add_thought(
    db: Session, reading: Reading, chapter: int | None, page: int | None, text: str
) -> None:
    text = _text(text)
    if not text:
        raise UserError("Write a few words first.")
    if page is not None and not 1 <= page <= MAX_PAGE:
        raise UserError(f"Page must be a number from 1 to {MAX_PAGE}.")
    reading.thoughts.append(Thought(chapter=_chapter(chapter), page=page, text=text))
    reading.updated_at = utcnow()
    db.commit()


def delete_thought(db: Session, reading: Reading, thought_id: int) -> bool:
    thought = next((t for t in reading.thoughts if t.id == thought_id), None)
    if thought is None:
        return False
    reading.thoughts.remove(thought)
    db.commit()
    return True


def _save_chapter(db: Session, reading: Reading, number: int | None, **values: object) -> None:
    db.execute(
        insert(ChapterNote)
        .values(reading_id=reading.id, number=_chapter(number), **values)
        .on_conflict_do_update(index_elements=["reading_id", "number"], set_=values)
    )
    reading.updated_at = utcnow()
    db.commit()
    db.expire_all()


def finish_chapter(
    db: Session, reading: Reading, number: int | None, point: str, reaction: str, to_try: str
) -> None:
    point = _text(point)
    if not point:
        raise UserError("Write the main point, even a rough one, or skip the chapter.")
    _save_chapter(
        db,
        reading,
        number,
        point=point,
        reaction=_text(reaction),
        to_try=_text(to_try),
        skipped=False,
    )


def skip_chapter(db: Session, reading: Reading, number: int | None) -> None:
    """Nothing to note. Never replaces answers that were already written."""
    if chapter_note(reading, _chapter(number)) is None:
        _save_chapter(db, reading, number, skipped=True)


def chapter_note(reading: Reading, number: int) -> ChapterNote | None:
    return next((c for c in reading.chapter_notes if c.number == number), None)


def chapter_thoughts(reading: Reading, number: int) -> list[Thought]:
    return [t for t in reading.thoughts if t.chapter == number]


def chapter_rows(reading: Reading) -> list[tuple[int, str, int]]:
    """(number, state, thoughts saved) for every chapter listed or with something in it."""
    notes = {c.number: c for c in reading.chapter_notes}
    numbers = {*range(1, len(reading.titles) + 1), *notes, reading.chapter}
    numbers |= {t.chapter for t in reading.thoughts}
    rows = []
    for n in sorted(numbers):
        count = len(chapter_thoughts(reading, n))
        if n in notes:
            state = "Skipped" if notes[n].skipped else "Done"
        elif n == reading.chapter:
            state = "Reading now"
        else:
            state = "In progress" if count else "Not started"
        rows.append((n, state, count))
    return rows


def delete_notes(db: Session, reading: Reading) -> None:
    db.delete(reading)
    db.commit()
