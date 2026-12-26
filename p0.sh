#!/usr/bin/env bash
# P0 close-out. Run from the waferloop repo root on a Linux Docker host.
# Needs: docker, python 3.12, make, k3d, kubectl, runsc (gVisor).
set -euo pipefail
mkdir -p build/p0
exec > >(tee "build/p0/p0-$(date +%F-%H%M).log") 2>&1

for c in docker python3 make k3d kubectl runsc; do
  command -v "$c" >/dev/null || { echo "missing: $c" >&2; exit 2; }
done

python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[all]"

make image-digest   # compare with BASE_IMAGE_DIGEST in images/tools.lock.env
make image
make image-verify
make baseline       # writes docs/baseline.json
make flow-repro     # flow_repro.json must show repro.identical: true
make flow-all

make cluster-up infra-apply infra-smoke

make sandbox-smoke
make sandbox-record RUNTIME=runsc

echo "Automated steps passed."
