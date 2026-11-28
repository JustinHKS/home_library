#!/bin/sh
# Apply database migrations, then hand over to the container's command (uvicorn).
set -e
alembic upgrade head
exec "$@"
