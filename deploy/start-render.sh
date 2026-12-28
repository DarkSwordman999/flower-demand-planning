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

export FLORAPLAN_ENVIRONMENT="${FLORAPLAN_ENVIRONMENT:-production}"
python - <<'PYTHON'
import os
from floraplan import db, migrate
from floraplan.bootstrap import ensure_base

migrate.upgrade()
with db.session() as session:
    ensure_base(session, admin_password=os.environ["FLORAPLAN_ADMIN_PASSWORD"])
PYTHON

unset FLORAPLAN_ADMIN_PASSWORD
exec uvicorn floraplan.main:app --no-access-log --host 0.0.0.0 --port "${PORT:-10000}" --proxy-headers \
    --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-*}" --timeout-keep-alive "${UVICORN_TIMEOUT_KEEP_ALIVE:-65}"
