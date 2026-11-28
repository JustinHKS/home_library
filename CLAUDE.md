# Home Library

Self-hosted catalog for physical books: organised by genre and physical location, with books added by scanning ISBN barcodes on a phone. It runs in Docker on a Raspberry Pi 4 (arm64) and is reached remotely over Tailscale HTTPS. It is published on public GitHub as a portfolio project, so code quality, tests and docs matter as much as features.

## Stack
- **Python 3.13, FastAPI, Jinja2 and htmx** (vendored). Pages are rendered on the server. There is no JS framework and no JS build step.
- **UI: Pico CSS v2** (vendored in `app/static/vendor/`) plus a small `app/static/css/app.css`. Minimalist and mobile-first, with a cover grid, bottom navigation on phones (Scan in the middle), system fonts, and automatic light/dark mode. This is a personal project, so **no company branding** (e.g. no Tanalink brand guidelines).
- **SQLite (WAL mode), SQLAlchemy 2.0 (typed `Mapped[]` models) and Alembic** for migrations.
- **httpx** (async) for Open Library and Google Books; **Pillow** for cover resizing.
- **@zxing/browser**, vendored in `app/static/vendor/`, for barcode scanning. It works on iOS Safari, unlike `BarcodeDetector`. No CDNs.
- **argon2-cffi** password hashing, Starlette `SessionMiddleware` signed cookies, CSRF tokens.
- Tooling: **uv** (deps + `uv.lock`), **ruff** (lint + format), **mypy**, **pytest** + **respx**, pre-commit (with gitleaks).
- Image: `python:3.13-slim`, multi-stage, non-root, **must build for linux/arm64 and linux/amd64**.
- CI: GitHub Actions runs lint, mypy and tests, then a buildx multi-arch push to GHCR.

## Layout
```
app/
  main.py config.py db.py models.py schemas.py auth.py cli.py
  services/   isbn, lookup, genre, covers, books, export  ← business logic lives here
  routers/    auth, scan, books, locations, genres, export ← thin: parse, call service, render
  templates/  pages + partials/ (htmx fragments)
  static/     css, js/scan.js, vendor/
migrations/   Alembic
tests/        unit + integration (TestClient); fixtures/ = recorded API JSON
scripts/backup.sh   deploy/ (prod compose, cron, Pi notes)
```
Runtime data (`data/library.db`, `data/covers/`) and `backups/` are gitignored.

## Commands
```
uv sync                                   # install deps
uv run uvicorn app.main:app --reload      # run locally → http://localhost:8000
docker compose up                         # dev in Docker (bind-mount, reload)
uv run pytest                             # tests
uv run ruff check --fix && uv run ruff format
uv run mypy app
uv run alembic revision --autogenerate -m "msg" && uv run alembic upgrade head
uv run python -m app.cli create-user <name>   # also: seed-genres
docker buildx build --platform linux/arm64 .  # verify Pi build
```

## Data model
- `users`: username (unique), password_hash. **Several users share one library, with no roles.** Users are created only via the CLI (no sign-up page).
- `locations`: room, bookcase, shelf, with unique (room, bookcase, shelf). It is displayed as `Living room > Bookcase A > Shelf 2`.
- `genres`: name (unique), keywords (comma-separated, drives suggestions), sort_order.
- `books`: isbn13 (nullable, indexed, **not unique**, since second copies are allowed), title, authors, publisher, year, cover_path, cover_url_source, genre_id, location_id, notes, added_by, added_at, updated_at.

## Key decisions
- **Scan flow:** the sticky current shelf is kept in the session. A scan or typed ISBN is POSTed to `/scan/lookup`, which returns a confirm-card partial (cover, title, suggested genre, duplicate warning). **One tap saves** and the camera resumes. Nothing is saved without that tap.
- **Lookup:** normalise to ISBN-13, try Open Library, and fall back to Google Books (optional `GOOGLE_BOOKS_API_KEY`). Both map to one `BookLookup` DTO. If both fail, show the manual form pre-filled with the ISBN.
- **Genre suggestion:** a pure function that scores Open Library/Google subjects against each genre's keywords. The user confirms or changes the genre with one tap.
- **Duplicates:** warn ("You already have N copies…") but never block.
- **Covers:** downloaded in a background task after save, resized to ≤600px JPEG, stored in `data/covers/<book_id>.jpg`, with a placeholder on failure.
- **Security:** every route except `/login` and `/healthz` requires login. CSRF on all POSTs, login rate limiting, and `Secure` cookies when `HTTPS_ONLY=true`.
- **HTTPS:** Tailscale handles it in dev and prod (`tailscale serve --bg 8000`). Everyday dev uses the typed-ISBN box on `localhost`. Real phone camera tests go through `tailscale serve` on the laptop.
- **Deploy:** the Pi pulls the image from GHCR and runs `deploy/docker-compose.prod.yml` (bound to 127.0.0.1:8000, `./data` volume). The container runs `alembic upgrade head` on start.
- **Backups:** `scripts/backup.sh` runs nightly from host cron. It uses `sqlite3 .backup` (never `cp` on a live DB) plus a tar of covers, and keeps 14 copies.

## Conventions
- Logic goes in `services/`, and routers stay thin. Services take a SQLAlchemy `Session` and plain arguments, which keeps them testable without HTTP.
- htmx fragments go in `templates/partials/`. Full pages extend `base.html`.
- **Tests never hit the network**: mock with respx using JSON in `tests/fixtures/`. Integration tests use a temporary SQLite DB.
- Every schema change gets an Alembic migration. Don't edit applied migrations.
- Type hints everywhere, and `mypy app` must pass. ruff is the formatter.
- **No secrets in the repo:** config comes from `.env` via pydantic-settings, and `.env.example` documents every variable. Never commit `.env`, `data/` or `backups/`.
- No new runtime dependency or CDN without a clear reason. JS stays small and vanilla.
- Keep the README current: setup, phone testing, deploy, backup/restore.

## Milestones
M0 skeleton → M1 data + auth → M2 locations & genres → M3 manual entry + browse → M4 lookup service → M5 scan page → M6 covers → M7 export & polish → M8 Pi deploy + backups → M9 README/portfolio finish. Each milestone ends runnable, tested and committed.
