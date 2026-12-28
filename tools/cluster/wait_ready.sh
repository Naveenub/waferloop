#!/usr/bin/env bash
# Wait for rollouts one at a time; on failure, name the one that is not ready and show why.
# `kubectl rollout status` on a list only says "timed out waiting for the condition".
# The first apply pulls every image into the cluster, so the default allows 15 minutes each.
#   tools/cluster/wait_ready.sh wl-data statefulset/qdrant [...]
set -uo pipefail
ns=${1:?usage: wait_ready.sh NAMESPACE KIND/NAME...}
shift
timeout=${ROLLOUT_TIMEOUT:-900s}
# A Deployment that had already passed its progress deadline (wl-api crash-loops until `make db-migrate`) keeps that
# condition after `rollout restart` until its old pod is gone (strategy Recreate), and `rollout status` then fails at once.
# Ask again for this many seconds before believing it.
grace=${STALE_DEADLINE_GRACE:-120}
log=$(mktemp)
trap 'rm -f "$log"' EXIT

rolled_out() {
  local until=$((SECONDS + grace))
  while true; do
    kubectl -n "$ns" rollout status "$1" --timeout="$timeout" 2>&1 | tee "$log" && return 0
    grep -q "exceeded its progress deadline" "$log" && [ "$SECONDS" -lt "$until" ] || return 1
    sleep 5
  done
}

for res in "$@"; do
  echo "wait_ready: $ns $res (up to $timeout)"
  rolled_out "$res" && continue
  app=${res#*/}
  echo "wait_ready: $ns $res is NOT ready. Diagnostics:" >&2
  {
    kubectl -n "$ns" get pods -l "app=$app" -o wide
    kubectl -n "$ns" describe pods -l "app=$app"
    kubectl -n "$ns" logs -l "app=$app" --all-containers --tail=60
    kubectl -n "$ns" logs -l "app=$app" --all-containers --tail=60 --previous
    kubectl -n "$ns" get pvc
  } >&2
  exit 1
done
