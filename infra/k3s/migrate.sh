#!/usr/bin/env bash
# Applies Alembic migrations to the dev Postgres through a temporary port-forward.
set -euo pipefail
pw=$(kubectl -n wl-data get secret pg-credentials -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d)
kubectl -n wl-data port-forward svc/postgres 5432:5432 >/dev/null 2>&1 &
pf=$!; trap 'kill $pf' EXIT
ready=0
for _ in $(seq 1 20); do
  if (echo > /dev/tcp/127.0.0.1/5432) 2>/dev/null; then ready=1; break; fi
  sleep 0.5
done
[ "$ready" = 1 ] || { echo "port-forward to postgres failed" >&2; exit 1; }
WL_PG_URL="postgresql+psycopg://waferloop:${pw}@127.0.0.1:5432/waferloop" alembic -c data/alembic.ini upgrade head
