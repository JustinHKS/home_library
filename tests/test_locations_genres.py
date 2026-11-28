import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.errors import UserError
from app.models import Book, Genre, Location
from app.services import genres, locations
from tests.conftest import get_csrf

# --- Locations: service ---------------------------------------------------------------------


def test_create_location_and_label(db: Session) -> None:
    loc = locations.create_location(db, " Living  room ", "Bookcase A", "Shelf 2")
    assert loc.label == "Living room > Bookcase A > Shelf 2"
    assert locations.create_location(db, "Hallway").label == "Hallway"


def test_location_requires_room_and_bookcase_for_shelf(db: Session) -> None:
    with pytest.raises(UserError, match="Room"):
        locations.create_location(db, "  ")
    with pytest.raises(UserError, match="bookcase"):
        locations.create_location(db, "Study", "", "Shelf 1")


def test_duplicate_location_is_case_insensitive(db: Session) -> None:
    locations.create_location(db, "Study", "Bookcase", "Shelf 1")
    with pytest.raises(UserError, match="already exists"):
        locations.create_location(db, "study", "BOOKCASE", "shelf 1")


def test_bulk_shelves_skip_existing(db: Session) -> None:
    locations.create_location(db, "Study", "Tall", "Shelf 2")
    created = locations.create_bookcase_shelves(db, "Study", "Tall", 3)
    assert [loc.shelf for loc in created] == ["Shelf 1", "Shelf 3"]
    with pytest.raises(UserError):
        locations.create_bookcase_shelves(db, "Study", "Tall", 0)


def test_locations_sort_naturally(db: Session) -> None:
    locations.create_bookcase_shelves(db, "Study", "Tall", 11)
    shelves = [loc.shelf for loc in locations.list_locations(db)]
    assert shelves[:3] == ["Shelf 1", "Shelf 2", "Shelf 3"]
    assert shelves[-1] == "Shelf 11"


def test_delete_location_keeps_books(db: Session) -> None:
    loc = locations.create_location(db, "Study", "A", "1")
    book = Book(title="Dune", location=loc)
    db.add(book)
    db.commit()
    assert locations.book_counts(db) == {loc.id: 1}
    locations.delete_location(db, loc)
    db.refresh(book)
    assert book.location_id is None


def test_update_location_rejects_clash(db: Session) -> None:
    locations.create_location(db, "Study", "A", "1")
    other = locations.create_location(db, "Study", "A", "2")
    with pytest.raises(UserError):
        locations.update_location(db, other, "Study", "A", "1")


# --- Genres: service -----------------------------------------------------------------------


def test_parse_keywords() -> None:
    assert genres.parse_keywords("Mystery,  crime\n detective , mystery,") == [
        "mystery",
        "crime",
        "detective",
    ]


def test_create_genre_orders_last(db: Session) -> None:
    first = genres.create_genre(db, "Poetry")
    second = genres.create_genre(db, "Drama", "plays, Theatre")
    assert second.sort_order > first.sort_order
    assert second.keywords == "plays, theatre"
    assert [g.name for g in genres.list_genres(db)] == ["Poetry", "Drama"]


def test_genre_name_unique_case_insensitive(db: Session) -> None:
    genres.create_genre(db, "Poetry")
    with pytest.raises(UserError):
        genres.create_genre(db, "poetry")


def test_seed_is_idempotent(db: Session) -> None:
    genres.create_genre(db, "Fiction", "my own keywords")
    added = genres.seed_default_genres(db)
    assert added == len(genres.DEFAULT_GENRES) - 1
    assert genres.seed_default_genres(db) == 0
    fiction = db.query(Genre).filter_by(name="Fiction").one()
    assert fiction.keywords == "my own keywords"  # never overwrites the user's edits


# --- Web -----------------------------------------------------------------------------------


def test_pages_require_login(client: TestClient) -> None:
    for path in ("/locations", "/genres"):
        assert client.get(path, follow_redirects=False).status_code == 303


def test_add_location_via_form(auth_client: TestClient, db: Session) -> None:
    token = get_csrf(auth_client, "/locations")
    response = auth_client.post(
        "/locations",
        data={
            "room": "Living room",
            "bookcase": "Bookcase A",
            "shelf_count": 3,
            "csrf_token": token,
        },
    )
    assert response.status_code == 200
    assert "Added 3 shelves" in response.text
    assert "Living room &gt; Bookcase A &gt; Shelf 3" in response.text
    assert db.query(Location).count() == 3


def test_add_location_error_rerenders(auth_client: TestClient) -> None:
    token = get_csrf(auth_client, "/locations")
    response = auth_client.post("/locations", data={"room": " ", "csrf_token": token})
    assert response.status_code == 400
    assert "Room is required" in response.text


def test_edit_and_delete_location(auth_client: TestClient, db: Session) -> None:
    loc = locations.create_location(db, "Study", "A", "1")
    token = get_csrf(auth_client, f"/locations/{loc.id}/edit")
    auth_client.post(
        f"/locations/{loc.id}",
        data={"room": "Office", "bookcase": "A", "shelf": "1", "csrf_token": token},
    )
    db.refresh(loc)
    assert loc.room == "Office"
    loc_id = loc.id
    auth_client.post(f"/locations/{loc_id}/delete", data={"csrf_token": token})
    db.expire_all()  # the test's session caches rows; re-read from the database
    assert db.get(Location, loc_id) is None


def test_missing_location_404(auth_client: TestClient) -> None:
    assert auth_client.get("/locations/999/edit").status_code == 404


def test_seed_and_edit_genre_via_web(auth_client: TestClient, db: Session) -> None:
    token = get_csrf(auth_client, "/genres")
    page = auth_client.post("/genres/seed", data={"csrf_token": token})
    assert "starter genres" in page.text
    genre = db.query(Genre).filter_by(name="Poetry").one()
    auth_client.post(
        f"/genres/{genre.id}",
        data={"name": "Poems", "keywords": "verse", "sort_order": 1, "csrf_token": token},
    )
    db.refresh(genre)
    assert (genre.name, genre.keywords, genre.sort_order) == ("Poems", "verse", 1)


def test_members_can_manage_shelves(client: TestClient, member: object) -> None:
    from tests.conftest import login

    login(client, "bob")
    assert client.get("/locations").status_code == 200
    assert client.get("/genres").status_code == 200
