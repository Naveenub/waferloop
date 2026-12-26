#!/usr/bin/env bash
# Step 3: WM-811K and bge-m3. Run from the repo root.
# Usage: bash step3.sh /path/to/LSWMD.pkl /path/to/bge-m3-dir
# LSWMD.pkl is a pickle: only unpickle it on a disposable VM or container.
set -uo pipefail
[ $# -eq 2 ] && [ -f "$1" ] && [ -d "$2" ] || { echo "usage: bash step3.sh LSWMD.pkl BGE_M3_DIR" >&2; exit 2; }
mkdir -p build/step3
exec > >(tee "build/step3/step3-$(date +%F-%H%M).log") 2>&1
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate || exit 2
pip install -e ".[all]" || exit 2

failed=()
run() { echo "=== make $*"; make "$@" || failed+=("make $*"); }

run fab-real "ARGS=--download-secom --wm811k-pkl $1 --calibrate"
export WL_BGEM3_MODEL="$2"
run bgem3-live
run sop-calibrate SOP_DIR=eval/sop_calibration/sops \
  QUESTIONS=eval/sop_calibration/questions.jsonl MODEL="$2"

echo "=== failed targets: ${#failed[@]}"
[ ${#failed[@]} -eq 0 ] || { printf '%s\n' "${failed[@]}"; exit 1; }
