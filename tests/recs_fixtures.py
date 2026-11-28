"""A small, realistic catalogue for recommendation tests (owned books + candidate pool)."""

from sqlalchemy.orm import Session

from app.models import Book, Genre, RecCandidate

# (title, authors, year, pages, subjects, description, rating_avg, rating_count, readers)
CANDIDATES = [
    ("Hyperion", "Dan Simmons", 1989, 482, "Science fiction, Space opera, Pilgrimage, Time",
     "Pilgrims travel to the Time Tombs on a far planet; epic science fiction.", 4.2, 900, 9000),
    ("Foundation", "Isaac Asimov", 1951, 255, "Science fiction, Galactic empire, Politics, Future",
     "A mathematician predicts the fall of the galactic empire.", 4.1, 1500, 15000),
    ("The Left Hand of Darkness", "Ursula K. Le Guin", 1969, 304,
     "Science fiction, Gender, Politics, Ice planet", "An envoy on a frozen planet where gender is fluid.", 4.1, 700, 8000),
    ("Children of Time", "Adrian Tchaikovsky", 2015, 600, "Science fiction, Evolution, Spiders, Terraforming",
     "Humanity's last survivors meet an evolved spider civilisation.", 4.3, 600, 7000),
    ("The Martian", "Andy Weir", 2011, 369, "Science fiction, Mars, Survival, Humor",
     "An astronaut stranded on Mars survives with science and jokes.", 4.4, 2500, 30000),
    ("Project Hail Mary", "Andy Weir", 2021, 476, "Science fiction, Space, Friendship, Humor",
     "A lone astronaut must save Earth, and makes an unlikely friend.", 4.5, 2000, 25000),
    ("Klara and the Sun", "Kazuo Ishiguro", 2021, 303, "Literary fiction, Artificial intelligence, Hope",
     "An artificial friend observes the family she serves.", 3.9, 800, 9000),
    ("The Thursday Murder Club", "Richard Osman", 2020, 382, "Cozy mystery, Retirement village, Murder, Humor",
     "Four friends in a retirement village investigate murders.", 4.0, 1200, 14000),
    ("The Murder at the Vicarage", "Agatha Christie", 1930, 288, "Cozy mystery, Village life, Detective, Murder",
     "Miss Marple solves a murder in a quiet English village.", 4.0, 1100, 12000),
    ("Gone Girl", "Gillian Flynn", 2012, 432, "Psychological thriller, Marriage, Suspense, Crime",
     "A wife disappears; dark twists about a marriage.", 4.0, 3000, 40000),
    ("The Silent Patient", "Alex Michaelides", 2019, 336, "Psychological thriller, Suspense, Therapy",
     "A therapist obsessed with a woman who stopped speaking.", 4.1, 2200, 26000),
    ("A Man Called Ove", "Fredrik Backman", 2012, 337, "Fiction, Grief, Friendship, Humor, Heartwarming",
     "A grumpy widower finds friendship with his new neighbours.", 4.4, 2100, 22000),
    ("The Midnight Library", "Matt Haig", 2020, 288, "Fiction, Regret, Hope, Second chances",
     "Between life and death, a library of lives she could have lived.", 4.0, 2400, 28000),
    ("Meditations", "Marcus Aurelius", 180, 254, "Philosophy, Stoicism, Ethics",
     "Private notes of a Roman emperor on living with virtue and calm.", 4.3, 1500, 16000),
    ("The Obstacle Is the Way", "Ryan Holiday", 2014, 224, "Self-help, Stoicism, Philosophy, Resilience",
     "Stoic principles for turning obstacles into opportunities, for beginners.", 4.1, 900, 9000),
    ("Atomic Habits", "James Clear", 2018, 320, "Self-help, Habits, Productivity, Psychology",
     "Small changes that build good habits and break bad ones.", 4.4, 3000, 35000),
    ("Pride and Prejudice", "Jane Austen", 1813, 432, "Classics, Romance, Marriage, England",
     "Elizabeth Bennet and Mr Darcy misjudge each other.", 4.3, 3500, 50000),
    ("Dracula", "Bram Stoker", 1897, 418, "Classics, Horror, Gothic, Vampires",
     "Count Dracula travels to England; gothic horror told in letters.", 4.0, 1800, 20000),
    ("Frankenstein", "Mary Shelley", 1818, 280, "Classics, Horror, Gothic, Science fiction",
     "A scientist creates life and is haunted by his creation.", 3.9, 2000, 24000),
    ("The Haunting of Hill House", "Shirley Jackson", 1959, 246, "Classics, Horror, Ghost stories, Gothic",
     "Four people stay in a house that is not sane.", 3.9, 900, 10000),
    ("Wonder", "R. J. Palacio", 2012, 315, "Juvenile fiction, Friendship, Kindness, School",
     "A boy with a facial difference starts school for the first time.", 4.4, 1600, 18000),
    ("Diary of a Wimpy Kid", "Jeff Kinney", 2007, 217, "Juvenile fiction, Humor, School, Diaries",
     "Greg's hilarious diary of middle school.", 4.0, 1400, 15000),
    ("The Hunger Games", "Suzanne Collins", 2008, 374, "Young adult fiction, Dystopia, Survival",
     "Katniss volunteers for a televised fight to the death.", 4.3, 4000, 45000),
    ("Mistborn", "Brandon Sanderson", 2006, 541, "Fantasy, Magic, Heist, Epic fantasy",
     "A street thief joins a crew planning to overthrow an immortal emperor.", 4.4, 1900, 21000),
    ("The Name of the Wind", "Patrick Rothfuss", 2007, 662, "Fantasy, Magic, Music, Epic fantasy",
     "Kvothe tells the story of how he became a legend.", 4.5, 2600, 30000),
    ("A Wizard of Earthsea", "Ursula K. Le Guin", 1968, 183, "Fantasy, Magic, Wizards, Coming of age",
     "A young wizard unleashes a shadow and must hunt it.", 4.0, 1300, 14000),
    ("Educated", "Tara Westover", 2018, 334, "Memoir, Education, Family",
     "A woman raised by survivalists teaches herself and earns a PhD.", 4.5, 2800, 32000),
    ("The Year of Magical Thinking", "Joan Didion", 2005, 227, "Memoir, Grief, Loss, Marriage",
     "A writer's year after her husband's sudden death; grief and hope.", 4.0, 900, 10000),
    ("Sapiens", "Yuval Noah Harari", 2011, 443, "History, Humanity, Anthropology",
     "A brief history of humankind.", 4.4, 3500, 40000),
    ("Rich Dad Poor Dad", "Robert Kiyosaki", 1997, 207, "Personal finance, Money, Investing",
     "Lessons about money from two fathers.", 4.0, 2000, 20000),
]  # fmt: skip

OWNED = [
    ("Dune", "Frank Herbert", 1965, 412, "Science fiction, Desert planet, Politics, Ecology",
     "Paul Atreides on the desert planet Arrakis; politics, religion and ecology.", "Science Fiction"),
    ("The Hobbit", "J. R. R. Tolkien", 1937, 310, "Fantasy, Dragons, Adventure, Quest",
     "Bilbo Baggins joins dwarves on a quest to reclaim treasure from a dragon.", "Fantasy"),
    ("Nineteen Eighty-Four", "George Orwell", 1949, 328, "Dystopia, Totalitarianism, Science fiction",
     "Winston Smith lives under the watch of Big Brother.", "Science Fiction"),
    ("The Thursday Murder Club", "Richard Osman", 2020, 382, "Cozy mystery, Retirement village",
     "Four friends investigate murders.", "Mystery & Thriller"),
]  # fmt: skip


def seed_catalogue(db: Session) -> None:
    genres: dict[str, Genre] = {}
    for title, authors, year, pages, subjects, description, genre in OWNED:
        if genre not in genres:
            genres[genre] = Genre(name=genre, keywords="")
            db.add(genres[genre])
        db.add(
            Book(title=title, authors=authors, year=year, pages=pages, subjects=subjects,
                 description=description, genre=genres[genre])
        )  # fmt: skip
    for i, (title, authors, year, pages, subjects, desc, rating, ratings, readers) in enumerate(
        CANDIDATES
    ):
        db.add(
            RecCandidate(
                work_key=f"/works/OL{i + 1}W", title=title, authors=authors, year=year,
                pages=pages, subjects=subjects, description=desc, rating_avg=rating,
                rating_count=ratings, readers=readers,
            )
        )  # fmt: skip
    db.commit()
