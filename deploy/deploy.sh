#!/bin/sh
# Deploy (or update) Home Library on the Raspberry Pi from your laptop.
#
#   deploy/deploy.sh                 # uses PI_HOST=raspberrypi.local
#   PI_HOST=192.168.1.50 deploy/deploy.sh
#
# Copies the compose file and scripts to ~/home-library on the Pi, creates .env on the first
# run (with a generated SECRET_KEY), installs the cron jobs (auto-update every 5 minutes,
# backup nightly), then pulls the latest image and restarts.
set -eu
PI_HOST="${PI_HOST:-raspberrypi.local}"
APP_DIR="${APP_DIR:-home-library}"
cd "$(dirname "$0")/.."

echo "→ Preparing ~/$APP_DIR on $PI_HOST"
ssh "$PI_HOST" "mkdir -p $APP_DIR/data $APP_DIR/scripts"
scp -q deploy/docker-compose.prod.yml "$PI_HOST:$APP_DIR/docker-compose.prod.yml"
scp -q scripts/backup.sh scripts/auto-update.sh "$PI_HOST:$APP_DIR/scripts/"

if ! ssh "$PI_HOST" "test -f $APP_DIR/.env"; then
  echo "→ Creating $APP_DIR/.env (first deploy)"
  scp -q deploy/env.production.example "$PI_HOST:$APP_DIR/.env"
  # The secret is generated on the Pi and never leaves it.
  ssh "$PI_HOST" "cd $APP_DIR && chmod 600 .env && \
    sed -i \"s|^SECRET_KEY=.*|SECRET_KEY=\$(openssl rand -base64 48 | tr -d '\\n/+=')|\" .env"
  echo
  echo "!! Edit the Pi's .env now: ssh $PI_HOST 'nano $APP_DIR/.env'"
  echo "!! Set PUBLIC_BASE_URL and CLOUDFLARE_TUNNEL_TOKEN, then run this script again."
  exit 0
fi

if ssh "$PI_HOST" "grep -qE '^CLOUDFLARE_TUNNEL_TOKEN=\$' $APP_DIR/.env"; then
  echo "!! CLOUDFLARE_TUNNEL_TOKEN is empty in ~/$APP_DIR/.env on the Pi. Set it and re-run."
  exit 1
fi

echo "→ Installing cron jobs (auto-update every 5 min, backup 03:00, discovery pool 1st/15th)"
# Replace only our own lines (tagged home-library) and keep anything else in the crontab.
ssh "$PI_HOST" "chmod +x $APP_DIR/scripts/*.sh && \
  { crontab -l 2>/dev/null | grep -v '# home-library' || true; \
    echo '*/5 * * * * \$HOME/$APP_DIR/scripts/auto-update.sh # home-library'; \
    echo '0 3 * * * \$HOME/$APP_DIR/scripts/backup.sh >> \$HOME/$APP_DIR/backup.log 2>&1 # home-library'; \
    echo '30 4 1,15 * * cd \$HOME/$APP_DIR && docker compose -f docker-compose.prod.yml exec -T app python -m app.cli refresh-recommendations >> refresh.log 2>&1 # home-library'; \
  } | crontab -"

echo "→ Pulling image and restarting"
ssh "$PI_HOST" "cd $APP_DIR && \
  docker compose -f docker-compose.prod.yml pull && \
  docker compose -f docker-compose.prod.yml up -d --remove-orphans && \
  docker image prune -f >/dev/null"

echo "→ Waiting for the app to be healthy"
for _ in $(seq 1 30); do
  if ssh "$PI_HOST" "curl -fsS localhost:8000/healthz" >/dev/null 2>&1; then
    echo "✓ Deployed. Status:"
    ssh "$PI_HOST" "cd $APP_DIR && docker compose -f docker-compose.prod.yml ps --format 'table {{.Service}}\t{{.Status}}'"
    exit 0
  fi
  sleep 2
done
echo "!! The app didn't become healthy. Logs:"
ssh "$PI_HOST" "cd $APP_DIR && docker compose -f docker-compose.prod.yml logs --tail 40 app"
exit 1
