# Home Library

A self-hosted catalog for physical books. Scan ISBN barcodes with your phone, organise books by
genre and shelf, and reach it from any browser through a Cloudflare Tunnel. Built with FastAPI, SQLite, Jinja and
htmx, and runs in Docker on a Raspberry Pi.

> **Status:** milestones 0–10 done: catalog, scanning, ebooks and recommendations, deployed on a Raspberry Pi. See [docs/DEPLOY.md](docs/DEPLOY.md).

## Quick start (development)

Requires [uv](https://docs.astral.sh/uv/) and, optionally, Docker.

```bash
cp .env.example .env
uv sync                                # creates .venv with Python 3.13 and dependencies
uv run uvicorn --factory app.main:create_app --reload   # http://localhost:8000
```

Or with Docker:

```bash
docker compose up --build
```

## Development

```bash
uv run pytest                      # tests
uv run ruff check . && uv run ruff format .
uv run mypy app
uv run pre-commit install          # run lint and secret scanning on every commit
```

## Roadmap

- [x] M0 Skeleton: app, Docker, CI
- [x] M1 Data model and login
- [x] M2 Locations, genres and invite links
- [x] M3 Manual entry, browse and search (mobile-first UI)
- [x] M4 ISBN lookup (Open Library, Google Books fallback) and genre suggestion
- [x] M5 Phone barcode scanning
- [x] M6 Cover caching and cover photo upload
- [x] M7 CSV export, error pages, home-screen icon
- [x] M8 Raspberry Pi deployment (Cloudflare Tunnel), security headers, backups
- [x] M9 Ebooks: EPUB upload, download, Send to Dropbox
- [x] M10 Discover: “what should I read?” recommendations (no LLM)
- [x] Borrowing: take a book or lend it to a guest, with a suggested shelf on return
- [x] Reading notes: private thoughts and recall by chapter, plus what each reader thought of the book
- [ ] M11 Docs and screenshots
