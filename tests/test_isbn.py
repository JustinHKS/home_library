import pytest

from app.services.isbn import clean, is_valid_isbn10, is_valid_isbn13, to_isbn13


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("9780141036144", "9780141036144"),  # Nineteen Eighty-Four (Penguin)
        ("978-0-14-103614-4", "9780141036144"),
        (" 978 0141036144 ", "9780141036144"),
        ("0141036141", "9780141036144"),  # ISBN-10 of the same book
        ("0-14-103614-1", "9780141036144"),
        ("080442957X", "9780804429573"),  # ISBN-10 with X check digit
        ("080442957x", "9780804429573"),
        ("9791032305690", "9791032305690"),  # 979 prefix
        ("978\u20100\u201014\u2010103614\u20104", "9780141036144"),  # Unicode hyphens
    ],
)
def test_to_isbn13_valid(raw: str, expected: str) -> None:
    assert to_isbn13(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "abc", "9780141036145", "0141036142", "1234567890123", "97801410361", "X141036141"],
)
def test_to_isbn13_invalid(raw: str) -> None:
    assert to_isbn13(raw) is None


def test_validators_are_strict() -> None:
    assert is_valid_isbn13("9780141036144")
    assert not is_valid_isbn13("0141036141")
    assert is_valid_isbn10("0141036141")
    assert not is_valid_isbn10("9780141036144")


def test_clean() -> None:
    assert clean(" 0-8044-2957-x ") == "080442957X"
