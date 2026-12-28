# Deploying to a Raspberry Pi

Home Library runs on a Raspberry Pi (arm64) in Docker and is published to the internet through a
**Cloudflare Tunnel**: no router ports are opened and your home IP stays private.

```
phone ──https──▶ Cloudflare ◀──outbound tunnel── cloudflared ──▶ app (FastAPI) ──▶ data/ (SQLite, covers)
                                                 └──────────── Raspberry Pi (Docker) ────────────┘
```

GitHub Actions builds the image for `linux/arm64` and publishes it to
`ghcr.io/justinhks/home-library`, so the Pi only downloads it; nothing is compiled on the Pi.

## 1. Prepare the Pi (once)

- 64-bit Raspberry Pi OS (check: `uname -m` prints `aarch64`).
- Docker with the compose plugin: `curl -fsSL https://get.docker.com | sh`, then
  `sudo usermod -aG docker $USER` and log out and back in.
- SSH access from your laptop with a key, e.g. in `~/.ssh/config`:

  ```
  Host raspberrypi.local
    User <you>
    IdentityFile ~/.ssh/raspberrypi_ed25519
  ```

## 2. Create the Cloudflare tunnel (once)

1. Your domain must be on Cloudflare (buying it through Cloudflare Registrar does this).
2. **Zero Trust → Networks → Tunnels → Create a tunnel → Cloudflared**, name it `home-library`.
3. Copy the token from the install command (the long value after `--token`). It's a secret;
   it only goes into the Pi's `.env`.
4. Add a **public hostname**: subdomain `books`, your domain, service type **HTTP**, URL
   **`app:8000`** (`app` is the container name on the Docker network).

## 3. Deploy

From the repo on your laptop:

```bash
PI_HOST=raspberrypi.local deploy/deploy.sh
```

The first run creates `~/home-library/.env` on the Pi with a generated `SECRET_KEY` and stops.
Fill in the rest:

```bash
ssh raspberrypi.local 'nano ~/home-library/.env'
# PUBLIC_BASE_URL=https://books.yourdomain.com
# CLOUDFLARE_TUNNEL_TOKEN=<token from step 2>
# GOOGLE_BOOKS_API_KEY=<optional, recommended>
```

Run `deploy/deploy.sh` again. It pulls the image, starts `app` and `cloudflared`, and waits for
the health check. Then create your admin account and the starter genres:

```bash
ssh -t raspberrypi.local 'cd ~/home-library && docker compose -f docker-compose.prod.yml exec app python -m app.cli create-user <name>'
ssh raspberrypi.local 'cd ~/home-library && docker compose -f docker-compose.prod.yml exec -T app python -m app.cli seed-genres'
```

Open `https://books.yourdomain.com`, sign in, and invite everyone else from **More → Invite people**.

## Automatic updates (continuous deployment)

GitHub can't reach the Pi (nothing is exposed), so the Pi pulls instead. `deploy.sh` installs
a cron job that runs `scripts/auto-update.sh` every 5 minutes:

```
git push ─▶ CI: lint, types, tests ─▶ publish image to GHCR
                                         │  (only if tests pass)
Pi, every 5 min: pull ─ new image? ─ yes ─▶ backup ─▶ recreate app (migrations run) ─▶ health check
                                    └ no ─▶ nothing to do
```

Outcomes are logged to `~/home-library/deploy.log` (`ssh pi 'tail ~/home-library/deploy.log'`).
If an update is unhealthy, the log says so; restore the backup taken just before it (see
**Restore** below). To pause automatic updates, comment out the `auto-update.sh` line with
`crontab -e` on the Pi. Re-running `deploy/deploy.sh` is still the way to roll out changes to
the compose file or scripts themselves.

## 4. Backups

`scripts/backup.sh` takes a consistent SQLite snapshot (SQLite's backup API, safe while the
app is running) plus a tarball of the covers into `~/home-library/data/backups/`, keeping 14.
Ebook files never change once uploaded, so they go into a single mirror,
`data/backups/ebooks/`, as hard links where possible: no extra space, yet a deleted ebook
is still recoverable.
`deploy.sh` schedules it nightly at 03:00 (the Pi's time zone).

Every automatic update also takes a database-only snapshot first,
`data/backups/library-pre-update-<stamp>.db`. Those are rotated separately (the last 3 are
kept), so a day with many deploys never pushes out the nightly backups.

Backups on the same SD card don't survive a dead card, so copy them off the Pi too: set
`BACKUP_RSYNC_TARGET=user@nas:/backups/home-library` in the crontab line, or pull them to
your laptop now and then with
`rsync -a raspberrypi.local:home-library/data/backups/ ~/library-backups/`.

### Restore

```bash
cd ~/home-library
docker compose -f docker-compose.prod.yml stop app
cp data/backups/library-<stamp>.db data/library.db   # or library-pre-update-<stamp>.db
rm -f data/library.db-wal data/library.db-shm
tar -xzf data/backups/covers-<stamp>.tar.gz -C data      # restores data/covers/ (skip for a pre-update snapshot: it has no covers tarball and data/covers/ is still current)
find data/backups/ebooks -maxdepth 1 -type f ! -name '*.replaced-*' \
  -exec cp -n {} data/ebooks/ \;                          # restores ebook files (one mirror)
docker compose -f docker-compose.prod.yml start app
```

## Discover (recommendations)

The embedding model is baked into the image, so nothing is downloaded at runtime. The pool of
books to suggest is filled from Open Library by `refresh-recommendations`. `deploy.sh` schedules
it for the 1st and 15th of each month at 04:30. After the first deploy, fill it once by hand
(it takes 10–40 minutes; progress is printed):

```bash
ssh pi 'cd ~/home-library && docker compose -f docker-compose.prod.yml exec -T app python -m app.cli refresh-recommendations'
```

Admins can also start a refresh from the Discover page while the pool is empty.

## Optional: "Send to Dropbox" for ebooks

1. Go to <https://www.dropbox.com/developers/apps> → **Create app** → **Scoped access** →
   **Full Dropbox** (e-readers sync their own folder, which an "App folder" app can't reach)
   → name it e.g. `Home Library (yourname)`.
2. **Permissions** tab: tick `files.content.write` and `account_info.read` → **Submit**.
3. **Settings** tab: under **Redirect URIs** add `https://library.yourdomain.com/dropbox/callback`
   (and `http://localhost:8000/dropbox/callback` for local development).
4. Copy the **App key** and **App secret** into the Pi's `.env` as `DROPBOX_APP_KEY` and
   `DROPBOX_APP_SECRET` (and optionally `DROPBOX_DEFAULT_FOLDER`), then run `deploy/deploy.sh`
   or `docker compose -f docker-compose.prod.yml up -d` on the Pi.
5. Each person opens **More → Send ebooks to Dropbox**, connects their Dropbox and sets the folder
   their e-reader syncs. A new app is in "development" mode, which allows up to 500 linked users.

## Optional: sign in with Cloudflare

Adds **Continue with Cloudflare** to the sign-in page. It opens only accounts that an admin gave an email address, and
it replaces passwords for everyone except admins, who can still use one at `/login?password=1`. So give every member an
email first (step 3), or they can't get in. New people who join with an invite link get theirs from Cloudflare.

1. **Cloudflare Zero Trust → Access controls → Applications → Create new application → SaaS application**: type the
   name `Home Library`, choose **OIDC**, and set scopes `openid`, `email`, `profile`; redirect URL
   `https://books.yourdomain.com/login/cloudflare/callback` (your `PUBLIC_BASE_URL`); **PKCE** on; and an Allow
   policy with the emails of the people who may use it. The client secret is shown only once.
2. Put the issuer, client ID and client secret in the Pi's `.env` as `CLOUDFLARE_LOGIN_ISSUER`,
   `CLOUDFLARE_LOGIN_CLIENT_ID` and `CLOUDFLARE_LOGIN_CLIENT_SECRET`, then run
   `docker compose -f docker-compose.prod.yml up -d` there.
3. In the app, open **More → Users** and fill in each person's Cloudflare email.

Taking someone off the Cloudflare policy stops new sign-ins, but doesn't sign them out here. Delete them under
**More → Users** to do that.

## Troubleshooting

| Symptom | Check |
|---|---|
| App won't start, logs mention `SECRET_KEY` or `PUBLIC_BASE_URL` | Production refuses placeholder secrets and needs an `https://` public URL in `.env`. |
| Cloudflare shows error 1033 | `cloudflared` isn't connected: `docker compose -f docker-compose.prod.yml logs cloudflared` (usually a wrong token). |
| Cloudflare shows 502 | The tunnel's public hostname must point to `http://app:8000`, and the app must be healthy. |
| `deploy.sh`: "Could not resolve hostname" | Use the Pi's IP: `PI_HOST=192.168.x.y deploy/deploy.sh`. |
| `docker compose pull` is denied | The GHCR package is private: GitHub → Packages → home-library → Package settings → Change visibility → Public. |
| Camera doesn't start | It needs HTTPS: use the `https://books…` address, not `localhost:8000` on the Pi. |
