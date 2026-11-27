#!/usr/bin/env bash
# Applies Alembic migrations to the dev Postgres through a temporary port-forward.
set -euo pipefail
kubectl -n wl-data port-forward svc/postgres 5432:5432 >/dev/null 2>&1 &
pf=$!; trap 'kill $pf' EXIT
for _ in $(seq 1 20); do (echo > /dev/tcp/127.0.0.1/5432) 2>/dev/null && break; sleep 0.5; done
alembic -c data/alembic.ini upgrade head
