#!/bin/sh
# Pull-based continuous deployment, run on the Pi by cron every 5 minutes (installed by
# deploy/deploy.sh). GitHub can't reach the Pi (nothing is exposed), so the Pi checks GHCR:
#
#   1. pull ghcr.io/justinhks/home-library:latest (only published after CI tests pass)
#   2. no new image → exit quietly
#   3. new image → back up the database (a pre-update snapshot; the last 3 are kept),
#      recreate the app (migrations run on start),
#      wait for the health check, log the outcome
#
# Log: ~/home-library/deploy.log
set -eu
cd "$(dirname "$0")/.."
COMPOSE="docker compose -f docker-compose.prod.yml"
LOG="deploy.log"

# One run at a time (a slow pull must not overlap the next cron tick).
exec 9>.auto-update.lock
flock -n 9 || exit 0

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

container=$($COMPOSE ps -q app 2>/dev/null || true)
running=$( [ -n "$container" ] && docker inspect -f '{{.Image}}' "$container" 2>/dev/null || echo none)

if ! $COMPOSE pull -q app >/dev/null 2>>"$LOG"; then
  log "pull failed (offline?); will retry"
  exit 0
fi
image=$($COMPOSE config --images | grep home-library | head -1)
latest=$(docker image inspect -f '{{.Id}}' "$image")
[ "$latest" = "$running" ] && exit 0

log "new image ${latest#sha256:} (was ${running#sha256:}); updating"
if [ -n "$container" ]; then
  # Snapshot before migrations touch the schema; the restore steps are in docs/DEPLOY.md.
  # The running container is the *old* image; one built before --pre-update existed rejects
  # the flag, so fall back to a plain backup rather than migrating with no snapshot.
  if ! $COMPOSE exec -T app python -m app.cli backup --pre-update >> "$LOG" 2>&1; then
    $COMPOSE exec -T app python -m app.cli backup >> "$LOG" 2>&1 || log "backup failed; continuing"
  fi
fi
$COMPOSE up -d >> "$LOG" 2>&1

for _ in $(seq 1 30); do
  status=$(docker inspect -f '{{.State.Health.Status}}' "$($COMPOSE ps -q app)" 2>/dev/null || echo starting)
  if [ "$status" = "healthy" ]; then
    log "update OK"
    docker image prune -f >/dev/null 2>&1 || true
    exit 0
  fi
  sleep 5
done
log "UPDATE UNHEALTHY: check '$COMPOSE logs app'; restore the backup above if needed"
exit 1
