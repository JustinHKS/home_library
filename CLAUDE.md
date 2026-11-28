# Home Library

Self-hosted catalog for physical books: organised by genre and physical location, with books added by scanning ISBN barcodes on a phone. It runs in Docker on a Raspberry Pi 4 (arm64) and is **publicly reachable in a normal browser** through a **Cloudflare Tunnel** at a subdomain of the user's own domain (no open router ports, home IP hidden, no app for visitors). It is published on public GitHub as a portfolio project, so code quality, tests and docs matter as much as features.

## Stack
- **Python 3.13, FastAPI, Jinja2 and htmx** (vendored). Pages are rendered on the server. There is no JS framework and no JS build step.
- **UI: Pico CSS v2** (vendored in `app/static/vendor/`) plus `app/static/css/app.css`. **Mobile-first: most users are on phones.** Base CSS targets phones and `@media (min-width: 768px)` adapts for desktop. A bottom tab bar (Library, Add, raised Scan, Shelves, More) replaces the top links on phones. Tap targets are at least 44px, inputs use 16px text (stops iOS zooming), and safe-area insets are respected. The library has a sticky search bar, a filter panel and removable filter chips. Primary form buttons are sticky above the tab bar. Icons are inline SVG macros (`templates/icons.html`). Check new pages at 390px wide first. This is a personal project, so **no company branding** (e.g. no Tanalink brand guidelines).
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
uv run uvicorn --factory app.main:create_app --reload      # run locally → http://localhost:8000
docker compose up                         # dev in Docker (bind-mount, reload)
uv run pytest                             # tests
uv run ruff check --fix && uv run ruff format
uv run mypy app tests migrations
uv run alembic revision --autogenerate -m "msg" && uv run alembic upgrade head
uv run python -m app.cli create-user <name>   # also: set-password, delete-user, list-users
docker buildx build --platform linux/arm64 .  # verify Pi build
```

## Data model
- `users`: username (unique, stored **lowercase**, so logins are case-insensitive), password_hash, is_admin. All users share one library. **Admins** (anyone created with the CLI) can invite people. **Members** (anyone who joined by invite) can do everything else.
- `invitations`: token_hash (SHA-256; the plain token is never stored, so a link is shown only once, when created), label, created_by, expires_at (1–30 days, default 7), used_at/used_by, revoked_at.
- `locations`: room (required), bookcase and shelf (may be empty), unique ignoring case. The label joins the non-empty parts: `Living room > Bookcase A > Shelf 2`. Sorted naturally, so Shelf 2 comes before Shelf 10. "Number of shelves" creates Shelf 1..N in one go.
- `genres`: name (unique, ignoring case), keywords (comma-separated, lowercase; drives suggestions), sort_order. `seed-genres` (CLI, or a button when the list is empty) adds 24 starter genres and never overwrites edits. Members and admins can both manage shelves and genres. Deleting either keeps its books, with that field emptied.
- `books`: isbn13 (nullable, indexed, **not unique**, since second copies are allowed), title, authors, publisher, year, cover_path, cover_url_source, genre_id, location_id, notes, added_by, added_at, updated_at.
- Planned additions, each with its own migration:
  - M4: `books.subjects` and `books.description`, from the lookup. The recommender matches on these.
  - M9: `books.format` (`physical` | `ebook`) plus ebook file fields. An ebook has no location; the UI shows "eBook" where the shelf would be.
  - M10: a `rec_candidates` table holding books that aren't in the library, refreshed from online sources.

## Key decisions
- **Scan flow (`routers/scan.py`, `static/js/scan.js`):** a sticky "Adding to" shelf selector (`POST /scan/shelf`, stored in the session). The camera uses ZXing's `BrowserMultiFormatOneDReader` (vendored UMD, global `ZXingBrowser`) and accepts only 978/979 EAN-13 codes. A decoded code fills the typed-ISBN box and submits the **same htmx form**, so camera and typing share `POST /scan/lookup`. That returns a confirm-card partial: cover, title, the current shelf, up to 3 ranked genre chips plus "Other genre…", and a grouped duplicate warning. **One tap on Save** (`POST /scan/save`) creates the book and returns a "saved" card plus an out-of-band "Added recently" list, with `HX-Trigger: scan:saved`, which makes the JS resume scanning. Nothing is saved without that tap. Scanning pauses while a card is open, and the camera preview shrinks so Save stays reachable. The same barcode is ignored for 8s after resuming. The camera is released when the tab is hidden, and auto-start is remembered in localStorage.
- **Scanner camera handling:** phones with several rear lenses (Samsung) often give the browser the ultra-wide lens, which can't focus close. `scan.js` therefore picks the main rear camera (sorted by label: lowest `camera2 N`, no ultra/tele) and remembers it. It requests 1920×1080 with continuous autofocus, and shows a camera picker, zoom and torch when the device supports them, plus tap-to-focus. ZXing is limited to EAN-13 with TRY_HARDER and scans every 150 ms.
- **Lookup resilience:** Open Library's books API sometimes times out, so it gets a 12 s timeout plus one retry, then falls back to the Open Library *search* API (`search.json?isbn=`), then Google Books. Failures are logged with `repr` (type plus message). **Title search** (`POST /scan/search`) finds books whose barcode is hidden (price tags); results with an ISBN reuse `/scan/lookup`.
- **Admin users page (`/admin/users`):** make or remove admins and delete users. You can't change your own role or delete yourself, and the last admin can't be removed (`services/users.set_admin` / `delete_user`).
- **Testing the camera without a phone:** headless Chrome with `--use-fake-device-for-media-stream --use-file-for-fake-video-capture=<barcode>.y4m` decodes a generated EAN-13 image. That was used to verify M5 end to end.
- **Lookup (`services/lookup.py`):** normalise to ISBN-13, try the Open Library Books API (`/api/books?jscmd=data`, one call), and fall back to Google Books. Both map to one `BookLookup` dataclass. Network errors, HTTP 429 and bad JSON are logged and treated as "not found" for that source, never as a crash. A single `httpx.AsyncClient` (User-Agent identifies the app) is created in the app lifespan and injected with `HttpClient` from `routers/deps.py`. **Google Books rate-limits anonymous requests heavily (HTTP 429), so set `GOOGLE_BOOKS_API_KEY` in production.** If both sources fail, show the manual form pre-filled with the ISBN. The Add page has "Look up by ISBN": `GET /books/new?lookup=1&isbn=…`.
- **Genre suggestion (`services/genre_suggest.py`):** a pure function. Each subject votes once, for the genre with the most specific matching keyword (whole words, plural allowed). Generic keywords that appear inside another genre's keyword ("fiction" in "science fiction") count a quarter. The algorithm is documented in the module docstring and tested against real Open Library subjects (1984 and Dune → Science Fiction, The Hobbit → Fantasy). The user confirms or changes the genre with one tap.
- **Duplicates:** warn ("You already have N copies…") but never block. The manual form answers 409 with the warning plus a hidden `confirm_copy=1`, so pressing Save again adds the copy.
- **Library search:** each word must match the title, authors, ISBN or publisher (LIKE with escaping). An ISBN typed with dashes still matches. Filters use `genre`/`location` set to an id or `none`, plus sort and page. With htmx, the `#results` partial is swapped in and the URL updated. Without JavaScript, it's a plain GET form.
- **Current shelf:** the last location used, by manual add or scan, is remembered in the session (`remember_location` in `routers/deps.py`) and preselected next time.
- **Covers (`services/covers.py`):** after a save, a FastAPI `BackgroundTask` (`schedule_cover_download`) downloads the looked-up cover. It is resized to fit 600×900, stored as a JPEG at `data/covers/<book_id>.jpg` (written atomically, mode 0644), and `book.cover_path` is set. **SSRF guard:** only HTTPS URLs on allowlisted hosts (openlibrary, archive.org, google) are fetched, every redirect hop is re-checked, downloads are capped at 5 MB, and content must be `image/*`. Pillow rejects non-images, images under 40px (Open Library's 1×1 placeholder) and anything over 40M pixels (decompression bombs). Users can also upload or take a cover photo on the add/edit form (up to 12 MB; EXIF rotation fixed), which replaces any looked-up URL. Covers are served at `/covers/<id>.jpg` (login required) with `Cache-Control: immutable`, and templates add `?v=<updated_at>` to bust the cache. Deleting a book deletes its file. `python -m app.cli fetch-covers` retries failed downloads. Without a cover, a coloured placeholder showing the title is drawn.
- **Security:** every route except `/login` and `/healthz` requires login. Logged-in routers declare `dependencies=[Depends(require_user), Depends(verify_csrf)]`. CSRF on all POSTs (hidden `csrf_token` field, or the `X-CSRF-Token` header that `base.html` sets for htmx). `Secure` cookies when `HTTPS_ONLY=true`, and the app refuses the placeholder `SECRET_KEY` in that mode.
- **Sessions** are Starlette signed cookies, so the server can't revoke one. Each session stores a fingerprint of the password hash, so changing a password logs out every device.
- **Login rate limit:** 5 attempts per **username** per 15 minutes, counted before the password check. Not per IP: behind Docker and the tunnel every client appears to come from the same address. In M8, add a second per-IP limit that reads `CF-Connecting-IP`, trusted only from the `cloudflared` container.
- **App factory:** there's no module-level `app`. Run with `uvicorn --factory app.main:create_app`. Tests build the app with temp settings and create the schema via Alembic, not `create_all`, so migrations are always exercised.
- **Public access and HTTPS (decided after M1; replaces Tailscale):** in prod, a `cloudflared` container in `deploy/docker-compose.prod.yml` connects out to Cloudflare. The domain is bought through Cloudflare Registrar (~$10/year), and the tunnel, DNS and TLS are free. `CLOUDFLARE_TUNNEL_TOKEN` lives only in the Pi's `.env`. The app port is never published on the Pi's network. No Cloudflare Access in front: the app's own login is the gate.
- **Because the site is public, M8 also adds:** security headers (HSTS, CSP, X-Content-Type-Options, frame-ancestors; `img-src` must allow the cover hosts used in scan-card previews), the per-IP login limit above, `HTTPS_ONLY=true`, and `PUBLIC_BASE_URL=https://books.<domain>`. With `HTTPS_ONLY=true` the app refuses to start unless `SECRET_KEY` is real and `PUBLIC_BASE_URL` is https (invite links depend on it).
- **Ids from forms and query strings** go through `services.books.parse_id` (ASCII digits only, bounded length), never `str.isdigit()` + `int()`.
- **Phone camera testing in dev:** everyday dev uses the typed-ISBN box on `localhost`. For the real camera, run a temporary Cloudflare quick tunnel to the laptop: `docker run --rm cloudflare/cloudflared tunnel --url http://host.docker.internal:8000`. It gives a random `*.trycloudflare.com` HTTPS address, which changes on every restart.
- **Deploy (`docs/DEPLOY.md`):** on pushes to main, CI publishes `ghcr.io/justinhks/home-library:{latest,sha-…}` (amd64+arm64). `deploy/deploy.sh` (run on the laptop, `PI_HOST=…`) copies `deploy/docker-compose.prod.yml` and `scripts/backup.sh` to `~/home-library` on the Pi. On first run it creates `.env` from `deploy/env.production.example` with a SECRET_KEY generated on the Pi. Then it pulls, runs `up -d` and waits for `/healthz`. Prod compose runs `app` (HTTPS_ONLY, TRUST_PROXY_HEADERS, FORWARDED_ALLOW_IPS=* so URLs are built as https; port published only on 127.0.0.1) and `cloudflared` (pinned tag, TUNNEL_TOKEN from `.env`, waits for the app to be healthy). The tunnel's public hostname points to `http://app:8000`. The container runs `alembic upgrade head` on start.
- **Security headers (`app/security.py`):** a strict CSP (`script-src 'self'`, `style-src 'self'`, img-src allows the cover hosts; htmx's injected indicator styles are disabled via the `htmx-config` meta tag), nosniff, frame-ancestors none, `Permissions-Policy: camera=(self)`, and HSTS when HTTPS_ONLY. **Login limits:** per username (5) and per IP (20 per 15 min). The IP comes from `CF-Connecting-IP` only when `TRUST_PROXY_HEADERS=true`.
- **Continuous deployment (pull-based):** GitHub can't reach the Pi, so `deploy.sh` installs cron jobs tagged `# home-library`. `scripts/auto-update.sh` runs every 5 minutes: it pulls `:latest` (published only after CI passes). If the image changed, it backs up, runs `up -d` and waits for the health check, logging to `~/home-library/deploy.log`, with a flock so runs never overlap. Nightly `backup.sh` runs at 03:00. Pushing to main is therefore a production deploy within about 5 minutes.
- **Backups:** `python -m app.cli backup [--keep 14]` (`services/backup.py`) uses SQLite's backup API (never `cp` on a live DB), runs an integrity check, and tars the covers into `data/backups/`, rotating old copies. `scripts/backup.sh` runs it from host cron on the Pi, with an optional rsync copy off the device. The restore steps are in `docs/DEPLOY.md`.

- **Invitations:** an admin creates a single-use link at `/admin/invites` and sends it however they like, as a **copyable link only, with no email or SMTP**. The invitee opens `/invite/<token>`, picks a username and password, and is logged in. Claiming the invite and creating the user happen in one transaction (`UPDATE … WHERE used_at IS NULL`). Links use `PUBLIC_BASE_URL` if set. Because the site is public, invitees only need a browser.
- **CSV export (`/export.csv`):** honours the library's q/genre/location filters, streams in chunks with its own DB session, starts with a UTF-8 BOM for Excel, and prefixes cells beginning `= + - @` with `'` (CSV-injection guard).
- **Errors (`app/error_pages.py`):** browsers get `error.html` (400/403/404/422/500, never leaking internals). htmx and API callers get short JSON. `static/js/app.js` sets `htmx.config.responseHandling` so 400/409/422 partials are swapped (the scan error card), and any other htmx failure shows a toast.
- **Home-screen app:** `static/manifest.webmanifest` (standalone) plus SVG/PNG icons in `static/icons/`, and `/favicon.ico`.
- **Ebooks (M9, built):** `books.format` is `physical` or `ebook`, so ebooks live in the same catalog. The UI shows "eBook" in place of a shelf, and the library has a format filter with an eBook badge on covers. **Admins** upload EPUBs at `/ebooks/upload` (up to 20 per request, 95 MB each, the Cloudflare free-plan body limit). `services/epub.py` reads the OPF metadata (title, creators, ISBN from dc:identifier, publisher, year, subjects, description) and the cover (EPUB3 `cover-image`, EPUB2 `<meta name="cover">`, or a filename fallback) using defusedxml, with zip-bomb caps and nothing extracted to disk. Files go to `data/ebooks/<id>.epub` and are deduplicated by SHA-256. When the EPUB has an ISBN, a background lookup fills gaps (subjects, description, pages, cover) without overwriting the EPUB's data. Every user can download (`/books/<id>/download`, `Title - Author.epub`). Only admins can delete ebooks, and deleting removes the file.
- **Send to Dropbox (M9):** each user links their own Dropbox at `/account/dropbox` via OAuth 2 code+PKCE with `token_access_type=offline`. Only the refresh token is stored, Fernet-encrypted with a key derived from SECRET_KEY. If SECRET_KEY changes, the user must relink. The Dropbox app must be **Full Dropbox** (e-readers sync their own folder), with scopes `files.content.write account_info.read` only. `POST /books/<id>/dropbox` (htmx) uploads to the user's folder (`users.dropbox_folder`, else `DROPBOX_DEFAULT_FOLDER`) with `mode=add, autorename`, and the `Dropbox-API-Arg` header is ASCII-escaped. A revoked or expired link is forgotten and the user is asked to reconnect. The feature is hidden unless `DROPBOX_APP_KEY` and `DROPBOX_APP_SECRET` are set.
- **Recommendations (M10):** no LLM, and **no per-user reading log** (all users share one library). The "What should I read?" box and "more like this" search the library first by subjects, genre and author. If a match is owned, show where it is (shelf or eBook). Otherwise use `rec_candidates`, labelled "not in your library". The candidates are refreshed every 2–4 weeks by host cron running `python -m app.cli refresh-recommendations`, from **Open Library** (trending, the library's genres/subjects, authors already owned) and **Google Books** (descriptions and categories). Questions are answered from the local table and never call the internet.

## Conventions
- Logic goes in `services/`, and routers stay thin. Services take a SQLAlchemy `Session` and plain arguments, which keeps them testable without HTTP.
- htmx fragments go in `templates/partials/`. Full pages extend `base.html`.
- Logged-in routers use `APIRouter(dependencies=PROTECTED)` and the `Db` alias from `routers/deps.py`.
- Forms follow POST → redirect (303) → GET, with `flash(request, msg)` for the notice. On a `UserError`, re-render the form with a 400 instead.
- **No inline JS** (`onclick`, `<script>` bodies): use `data-*` hooks in `static/js/app.js` (`data-confirm`, `data-copy`, `data-autosubmit`), so production can use a strict CSP.
- Navigation: on phones the bottom tab bar, on desktop the links in the top bar. Secondary pages (Genres, Export, Invites, Sign out) are listed on `/more`.
- **Tests never hit the network**: mock with respx using JSON in `tests/fixtures/` (see its README for where each file came from). Async tests just use `async def` (pytest-asyncio, auto mode). Integration tests use a temporary SQLite DB.
- Every schema change gets an Alembic migration. Don't edit applied migrations.
- Datetime columns use `UTCDateTime` (in `models.py`), not bare `DateTime`. SQLite drops timezones, and this type stores UTC and returns aware values. Always use `utcnow()`, never naive datetimes. `migrations/env.py` writes it into migrations as `sa.DateTime(timezone=True)`.
- Validation errors that are safe to show the user raise `UserError` (from `app/errors.py`). Routers catch it and re-render the form with a 400.
- Type hints everywhere, and `mypy app` must pass. ruff is the formatter.
- **No secrets in the repo:** config comes from `.env` via pydantic-settings, and `.env.example` documents every variable. Never commit `.env`, `data/` or `backups/`.
- No new runtime dependency or CDN without a clear reason. JS stays small and vanilla.
- Keep the README current: setup, phone testing, deploy, backup/restore.

## Milestones
M0 skeleton ✅ → M1 data + auth ✅ → M2 locations & genres → M3 manual entry + browse → M4 lookup service (+ subjects/description) → M5 scan page → M6 covers → M7 export & polish → M8 Pi deploy + backups → M9 ebooks → M10 recommendations → M11 README/portfolio finish. Each milestone ends runnable, tested and committed.
