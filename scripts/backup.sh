#!/bin/sh
# Nightly backup, run on the Pi from cron (see docs/DEPLOY.md):
#   0 3 * * * /home/<you>/home-library/scripts/backup.sh >> /home/<you>/home-library/backup.log 2>&1
#
# Takes a consistent SQLite snapshot and a covers tarball into data/backups/, keeping 14.
# Optional off-device copy: set BACKUP_RSYNC_TARGET (e.g. "nas:/backups/home-library").
set -eu
cd "$(dirname "$0")/.."
echo "== $(date -u +%Y-%m-%dT%H:%M:%SZ) backup"
docker compose -f docker-compose.prod.yml exec -T app python -m app.cli backup --keep "${BACKUP_KEEP:-14}"
if [ -n "${BACKUP_RSYNC_TARGET:-}" ]; then
  rsync -a --delete data/backups/ "$BACKUP_RSYNC_TARGET/"
  echo "copied to $BACKUP_RSYNC_TARGET"
fi
