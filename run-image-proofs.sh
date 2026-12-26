#!/usr/bin/env bash
# Builds the pinned tool image and runs the proofs that depend on it (P0, then P4).
# Run from the waferloop repo root on a machine with Docker and Python 3.12+:  bash run-image-proofs.sh
# Logs and a summary go to build/proofs/<UTC time>/. P1 and P2 evals are not run (hours of compute).
set -uo pipefail

[ -f Makefile ] && [ -f images/tools.lock.env ] || { echo "run this from the waferloop repo root" >&2; exit 2; }
for c in docker make git; do command -v "$c" >/dev/null || { echo "missing: $c" >&2; exit 2; }; done
docker info >/dev/null 2>&1 || { echo "Docker daemon is not reachable" >&2; exit 2; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "Python 3.12+ required" >&2; exit 2; }

out="build/proofs/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$out"
# Outside the repo, so the virtualenv never enters the Docker build context.
venv="${WL_VENV:-$HOME/.cache/waferloop-venv}"
python3 -m venv "$venv" && . "$venv/bin/activate" && pip install -q -e ".[dev]" || { echo "python setup failed" >&2; exit 2; }

{ date -u; uname -a; docker --version; nproc; free -g; df -h .; git rev-parse HEAD 2>/dev/null; } >"$out/host.txt" 2>&1

failed=0
step() { # step <make target>
  echo "== make $1"
  if make "$1" 2>&1 | tee "$out/$1.log"; then echo "PASS $1" >>"$out/summary.txt"
  else echo "FAIL $1" >>"$out/summary.txt"; failed=1; return 1; fi
}
finish() { echo; cat "$out/summary.txt"; echo "logs: $out"; exit "$failed"; }

# Nothing below means anything without a good image, so stop if these fail.
step image || finish
step image-verify || finish

# Independent of each other: run them all so one failure does not hide the next.
step image-signoff-smoke
step baseline
step flow-repro
step ibex-slang-check   # a failure only means: keep the ibex source_edits entry
step analog-gate-sky130
step analog-signoff

cp -f docs/baseline.md docs/baseline.json flow_repro.json analog_gate_sky130.json analog_signoff.json \
  eval/reports/signoff_smoke.json "$out/" 2>/dev/null
finish
