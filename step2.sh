#!/usr/bin/env bash
# Step 2: P4, P2, P1. Run from the repo root after p0.sh has built the image.
# Set WL_GATEWAY_URL for the LLM passes.
set -uo pipefail
mkdir -p build/step2
exec > >(tee "build/step2/step2-$(date +%F-%H%M).log") 2>&1
. .venv/bin/activate || exit 2

failed=()
run() { echo "=== make $*"; make "$@" || failed+=("make $*"); }

# P4 analog
run analog-gate-sky130
run analog-signoff
run sram-signoff

# P2 verify and signoff
run image-signoff-smoke
run flow-uart_tx flow-fifo_sync flow-alu32 flow-picorv32 flow-axis_switch flow-axis_crosspoint
run eval-p2-fixer
[ -n "${WL_GATEWAY_URL:-}" ] && run eval-p2 ARGS=--llm || echo "eval-p2 --llm skipped or failed"

# P1 design MVP (long)
run ibex-slang-check
run eval-p1

echo "=== failed targets: ${#failed[@]}"
[ ${#failed[@]} -eq 0 ] || { printf '%s\n' "${failed[@]}"; exit 1; }
