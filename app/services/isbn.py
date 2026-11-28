"""ISBN helpers. Books are stored with ISBN-13; ISBN-10 input is converted.

ISBN-10 check digit: weights 10..1, sum divisible by 11 ("X" means 10).
ISBN-13 check digit: weights alternate 1, 3, sum divisible by 10. Every ISBN-10 maps to an
ISBN-13 by prefixing "978" and recomputing the check digit.
"""

import re

# Spaces, dots, ASCII hyphen and the Unicode hyphens/dashes people paste from websites.
_NON_ISBN_CHARS = re.compile("[\\s.\\-\u2010\u2011\u2012\u2013\u2014]")


def clean(raw: str) -> str:
    """Drop spaces, dashes and dots; uppercase a trailing x."""
    return _NON_ISBN_CHARS.sub("", raw).upper()


def is_valid_isbn10(isbn: str) -> bool:
    if not re.fullmatch(r"\d{9}[\dX]", isbn):
        return False
    total = sum((10 - i) * (10 if ch == "X" else int(ch)) for i, ch in enumerate(isbn))
    return total % 11 == 0


def _isbn13_check_digit(first12: str) -> str:
    total = sum(int(ch) * (3 if i % 2 else 1) for i, ch in enumerate(first12))
    return str((10 - total % 10) % 10)


def is_valid_isbn13(isbn: str) -> bool:
    return (
        re.fullmatch(r"97[89]\d{10}", isbn) is not None
        and _isbn13_check_digit(isbn[:12]) == isbn[12]
    )


def to_isbn13(raw: str) -> str | None:
    """Return the ISBN-13 for a valid ISBN-10 or ISBN-13 (any formatting), else None."""
    isbn = clean(raw)
    if is_valid_isbn13(isbn):
        return isbn
    if is_valid_isbn10(isbn):
        first12 = "978" + isbn[:9]
        return first12 + _isbn13_check_digit(first12)
    return None
