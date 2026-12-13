#!/usr/bin/env bash
# Applies Alembic migrations to the dev Postgres through a temporary port-forward.
set -euo pipefail
pw=$(kubectl -n wl-data get secret pg-credentials -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d)
app_pw=$(kubectl -n wl-data get secret pg-credentials -o jsonpath='{.data.APP_PASSWORD}' | base64 -d)
[ -n "$app_pw" ] || { echo "pg-credentials has no APP_PASSWORD (wl_app login)" >&2; exit 1; }
audit_pw=$(kubectl -n wl-data get secret pg-credentials -o jsonpath='{.data.AUDIT_PASSWORD}' | base64 -d)
[ -n "$audit_pw" ] || { echo "pg-credentials has no AUDIT_PASSWORD (wl_audit login)" >&2; exit 1; }
kubectl -n wl-data port-forward svc/postgres 5432:5432 >/dev/null 2>&1 &
pf=$!; trap 'kill $pf' EXIT
ready=0
for _ in $(seq 1 20); do
  if (echo > /dev/tcp/127.0.0.1/5432) 2>/dev/null; then ready=1; break; fi
  sleep 0.5
done
[ "$ready" = 1 ] || { echo "port-forward to postgres failed" >&2; exit 1; }
WL_PG_URL="postgresql+psycopg://waferloop:${pw}@127.0.0.1:5432/waferloop" alembic -c data/alembic.ini upgrade head
# Migration 0004 creates wl_app as NOLOGIN; enable login out of band so no credential is in a migration.
printf "alter role wl_app login password :'pw';\n" | kubectl -n wl-data exec -i statefulset/postgres -- \
  psql -U waferloop -d waferloop -v ON_ERROR_STOP=1 -v pw="$app_pw" -f - >/dev/null
# Migration 0005 creates wl_audit as NOLOGIN too: the audit shipper's role (insert/select on audit_event).
printf "alter role wl_audit login password :'pw';\n" | kubectl -n wl-data exec -i statefulset/postgres -- \
  psql -U waferloop -d waferloop -v ON_ERROR_STOP=1 -v pw="$audit_pw" -f - >/dev/null  
echo "app connects as: postgresql+psycopg://wl_app:<APP_PASSWORD>@postgres:5432/waferloop (never the owner)"
