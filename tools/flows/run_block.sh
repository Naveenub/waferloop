#!/usr/bin/env bash
# Usage: tools/flows/run_block.sh <block>   (e.g. ibex)
# Fetches the pinned source on the host (network only for this step), then runs LibreLane sandboxed.
set -euo pipefail
cd "$(dirname "$0")/../.."
BLOCK="${1:?usage: run_block.sh <block>}"
B=tools/flows/$BLOCK
[ -f "$B/config.yaml" ] || { echo "no flow config for '$BLOCK' in $B" >&2; exit 2; }
source images/tools.lock.env
source tools/sandbox/runtime.sh   # sets RUNTIME_FLAG; refuses a weak runtime when WAFERLOOP_TENANCY=multi
source "$B/source.env"

RUN=tools/flows/work/$BLOCK
rm -rf "$RUN" && mkdir -p "$RUN/src"

git -C "$RUN/src" init -q
git -C "$RUN/src" fetch -q --depth 1 "$REPO_URL" "$REV"
git -C "$RUN/src" checkout -q FETCH_HEAD
[ "$(git -C "$RUN/src" rev-parse HEAD)" = "$REV" ] || { echo "fetched rev != pinned rev" >&2; exit 1; }
# Optional per-block source patch, applied on top of the verified pinned rev (never on a different one).
# ibex: yosys-slang rejects a variable initializer that reads nets (ibex_top.sv gen_noscramble).
if [ -f "$B/source.patch" ]; then
  git -C "$RUN/src" apply --whitespace=nowarn "$PWD/$B/source.patch" || { echo "$B/source.patch does not apply to $REV" >&2; exit 1; }
fi
rm -rf "$RUN/src/.git"
find "$B" -maxdepth 1 -type f ! -name source.env ! -name source.patch -exec cp {} "$RUN/" \;

rc=0
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp --read-only --network=none --cap-drop=ALL --security-opt no-new-privileges \
  --ipc=none --pull=never $RUNTIME_FLAG --ulimit=core=0 --ulimit=nofile=4096:4096 \
  --cpus=4 --memory=12g --memory-swap=12g --pids-limit=2048 --tmpfs /tmp:rw,exec,nosuid,nodev,size=2g \
  -v "$PWD/$RUN:/work:rw" -w /work "$IMAGE_TAG" \
  timeout 7200 librelane --pdk sky130A --manual-pdk --pdk-root /opt/pdk --run-tag "$BLOCK" config.yaml || rc=$?
[ -f "$RUN/runs/$BLOCK/final/metrics.json" ] || { echo "no final/metrics.json (exit $rc); see $RUN/runs/$BLOCK" >&2; exit "$((rc ? rc : 1))"; }
echo "ok: $RUN/runs/$BLOCK/final/metrics.json"
exit "$rc"
