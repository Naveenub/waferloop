#!/bin/sh
# Usage: ciel-enable.sh <pdk-family> <version-hash>. Run by tools-sky130.Dockerfile at build time.
# PDK tarballs come from GitHub releases and one dropped TLS handshake fails `ciel`, so retry with backoff.
# A failed `ciel` download removes its partial version directory, so each attempt starts clean.
family="$1" hash="$2"
tries="${CIEL_TRIES:-6}" delay="${CIEL_DELAY:-15}"
[ -n "$family" ] && [ -n "$hash" ] || { echo "usage: $0 <pdk-family> <version-hash>" >&2; exit 2; }
n=1
while :; do
  nix-shell /opt/librelane --run "ciel enable --pdk-family $family --pdk-root /opt/pdk $hash" && exit 0
  [ "$n" -ge "$tries" ] && { echo "ciel enable $family failed after $tries attempts" >&2; exit 1; }
  echo "ciel enable $family failed (attempt $n of $tries); retrying in $((n * delay))s" >&2
  sleep $((n * delay))
  n=$((n + 1))
done
