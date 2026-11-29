#!/usr/bin/env bash
# Checks each dev service from inside the cluster. Needs kubectl pointed at the dev cluster.
set -uo pipefail
fail=0
probe() { # name namespace url
  local pod="smoke-$1-$RANDOM" phase=""
  kubectl -n "$2" run "$pod" --restart=Never --image=curlimages/curl:8.10.1 -- \
    curl -fsS -m 10 --retry 5 --retry-delay 2 --retry-connrefused -o /dev/null "$3" >/dev/null 2>&1
  for _ in $(seq 1 60); do
    phase=$(kubectl -n "$2" get pod "$pod" -o jsonpath='{.status.phase}' 2>/dev/null)
    case "$phase" in Succeeded|Failed) break ;; esac
    sleep 2
  done
  kubectl -n "$2" delete pod "$pod" --now --wait=false >/dev/null 2>&1
  if [ "$phase" = Succeeded ]; then echo "ok    $1"; else echo "FAIL  $1 ($3) phase=${phase:-unknown}"; fail=1; fi}
probe qdrant     wl-data     http://qdrant.wl-data:6333/readyz
probe temporal-ui wl-workflow http://temporal-ui.wl-workflow:8080/
probe langfuse   wl-obs      http://langfuse.wl-obs:3000/api/public/health
probe prometheus wl-obs      http://prometheus.wl-obs:9090/-/ready
probe grafana    wl-obs      http://grafana.wl-obs:3000/api/health
probe litellm    wl-workflow http://litellm.wl-workflow:4000/health/liveliness
if kubectl -n wl-data exec postgres-0 -- psql -U waferloop -d waferloop -tc \
    "select count(*) from pg_database where datname in ('temporal','temporal_visibility','langfuse')" | grep -q 3; then
  echo "ok    postgres (+ temporal/langfuse databases)"; else echo "FAIL  postgres databases"; fail=1; fi
if [ "$(kubectl -n wl-data get job s3-make-buckets -o jsonpath='{.status.succeeded}')" = "1" ]; then
  echo "ok    s3 buckets created"; else echo "FAIL  s3 bucket job not complete"; fail=1; fi
exit $fail
