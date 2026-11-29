#!/usr/bin/env bash
# Real-Docker sandbox smoke (docs/sandbox-policy.md, Verification). Records nothing; exits non-zero on failure.
#   bash tools/sandbox/smoke.sh                                   # runc, tool image (built by `make image`)
#   WL_SMOKE_IMAGE=ubuntu:24.04 bash tools/sandbox/smoke.sh        # any already-pulled image with sh + coreutils
#   WAFERLOOP_SANDBOX_RUNTIME=runsc WAFERLOOP_TENANCY=multi bash tools/sandbox/smoke.sh   # gVisor
set -euo pipefail
cd "$(dirname "$0")/../.."
source images/tools.lock.env
source tools/sandbox/runtime.sh
docker image inspect "${WL_SMOKE_IMAGE:-${WAFERLOOP_TOOLS_IMAGE:-$IMAGE_TAG}}" >/dev/null 2>&1 || {
  echo "image not present; run 'make image' or pull one and set WL_SMOKE_IMAGE (sandbox is --pull=never)" >&2; exit 2; }
WL_DOCKER_SMOKE=1 exec python3 -m pytest -v -p no:cacheprovider adapters/open/test_sandbox_smoke.py "$@"
