#!/bin/sh
set -eu

: "${FLORAPLAN_DATABASE_URL:?Set the Render Postgres connection string}"
: "${FLORAPLAN_ADMIN_PASSWORD:?Set a unique administrator password}"

case "$FLORAPLAN_DATABASE_URL" in
    postgresql://*) FLORAPLAN_DATABASE_URL="postgresql+psycopg://${FLORAPLAN_DATABASE_URL#postgresql://}" ;;
    postgres://*) FLORAPLAN_DATABASE_URL="postgresql+psycopg://${FLORAPLAN_DATABASE_URL#postgres://}" ;;
    postgresql+psycopg://*) ;;
    *) echo "Render requires a PostgreSQL connection string" >&2; exit 1 ;;
esac
export FLORAPLAN_DATABASE_URL

python - <<'PYTHON'
import os
from floraplan import db, migrate
from floraplan.bootstrap import ensure_base

migrate.upgrade()
with db.session() as session:
    ensure_base(session, admin_password=os.environ["FLORAPLAN_ADMIN_PASSWORD"])
PYTHON

exec uvicorn floraplan.main:app --host 0.0.0.0 --port "${PORT:-10000}" --proxy-headers
