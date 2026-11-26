#!/usr/bin/env bash
# P0 item 3: PicoRV32 -> GDS on SKY130 inside the pinned image, then record the baseline.
# Needs: docker, network for the one-time source fetch only. The flow itself runs with --network=none.
set -euo pipefail
cd "$(dirname "$0")/../.."
source images/tools.lock.env

D=tools/baseline/picorv32
RUN=tools/baseline/work
rm -rf "$RUN" && mkdir -p "$RUN/src" "$RUN/runs"

# 1. Fetch the pinned source on the host (the sandbox has no network).
curl -fsSL "https://raw.githubusercontent.com/YosysHQ/picorv32/${PICORV32_SHA}/picorv32.v" -o "$RUN/src/picorv32.v"
cp "$D/config.yaml" "$RUN/config.yaml"
sha256sum "$RUN/src/picorv32.v" | cut -d' ' -f1 > "$RUN/picorv32.sha256"

# 2. Run the flow sandboxed.
docker run --rm --read-only --network=none --cap-drop=ALL --security-opt no-new-privileges \
  --cpus=4 --memory=12g --pids-limit=2048 --tmpfs /tmp:rw,exec,size=2g \
  -v "$PWD/$RUN:/work:rw" -w /work "$IMAGE_TAG" \
  timeout 7200 librelane --pdk sky130A --manual-pdk --pdk-root /opt/pdk --run-tag baseline config.yaml

# 3. Pull tool versions out of the image and record.
docker run --rm --entrypoint cat "$IMAGE_TAG" /opt/tool-versions.txt > "$RUN/tool-versions.txt"
python3 tools/baseline/record_baseline.py \
  --run-dir "$RUN/runs/baseline" --config "$D/config.yaml" \
  --tool-versions "$RUN/tool-versions.txt" --source-sha256 "$(cat "$RUN/picorv32.sha256")" \
  --lock images/tools.lock.env --out-json docs/baseline.json --out-md docs/baseline.md
