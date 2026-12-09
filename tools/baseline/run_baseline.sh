#!/usr/bin/env bash
# P0 item 3: PicoRV32 -> GDS on SKY130 inside the pinned image, then record the baseline.
# Needs: docker, network for the one-time source fetch only. The flow itself runs with --network=none.
set -euo pipefail
cd "$(dirname "$0")/../.."
source images/tools.lock.env
source tools/sandbox/runtime.sh   # sets RUNTIME_FLAG; refuses a weak runtime when WAFERLOOP_TENANCY=multi

# Fail before anything is deleted or fetched if this host cannot run the baseline at all.
command -v docker >/dev/null || { echo "docker not found: make baseline needs a Docker host (the flow runs in $IMAGE_TAG)" >&2; exit 2; }
docker image inspect "$IMAGE_TAG" >/dev/null 2>&1 \
  || { echo "image $IMAGE_TAG is not built here (docker run uses --pull=never); run: make image" >&2; exit 2; }

D=tools/baseline/picorv32
RUN=tools/baseline/work
rm -rf "$RUN" && mkdir -p "$RUN/src" "$RUN/runs"

# 1. Fetch the pinned source on the host (the sandbox has no network).
curl -fsSL "https://raw.githubusercontent.com/YosysHQ/picorv32/${PICORV32_SHA}/picorv32.v" -o "$RUN/src/picorv32.v"
cp "$D/config.yaml" "$RUN/config.yaml"
sha256sum "$RUN/src/picorv32.v" | cut -d' ' -f1 > "$RUN/picorv32.sha256"

# 2. Run the flow sandboxed (policy: docs/sandbox-policy.md; flags must match adapters/open/runner.py). Runs as the host uid so the bind mount is writable; HOME goes to the tmpfs.
# A failed flow must not skip step 3: the recorder then reports "incomplete" instead of nothing.
rc=0
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp --read-only --network=none --cap-drop=ALL --security-opt no-new-privileges \
  --ipc=none --pull=never $RUNTIME_FLAG --ulimit=core=0 --ulimit=nofile=4096:4096 \
  --cpus=4 --memory=12g --memory-swap=12g --pids-limit=2048 --tmpfs /tmp:rw,exec,nosuid,nodev,size=2g \
  -v "$PWD/$RUN:/work:rw" -w /work "$IMAGE_TAG" \
  timeout 7200 librelane --pdk sky130A --manual-pdk --pdk-root /opt/pdk --run-tag baseline config.yaml || rc=$?
[ -f "$RUN/runs/baseline/final/metrics.json" ] || { echo "flow produced no final/metrics.json (exit $rc); see $RUN/runs/baseline" >&2; exit "$((rc ? rc : 1))"; }

# 3. Pull tool versions out of the image and record.
docker run --rm --user "$(id -u):$(id -g)" --read-only --network=none --cap-drop=ALL \
  --security-opt no-new-privileges --pull=never $RUNTIME_FLAG --entrypoint cat "$IMAGE_TAG" /opt/tool-versions.txt > "$RUN/tool-versions.txt"
python3 tools/baseline/record_baseline.py \
  --run-dir "$RUN/runs/baseline" --config "$D/config.yaml" \
  --tool-versions "$RUN/tool-versions.txt" --source-sha256 "$(cat "$RUN/picorv32.sha256")" \
  --lock images/tools.lock.env --out-json docs/baseline.json --out-md docs/baseline.md
exit "$rc"
