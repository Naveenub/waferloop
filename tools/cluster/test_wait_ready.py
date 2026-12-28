"""wait_ready.sh against a fake kubectl: a stale progress-deadline error is retried, a lasting one fails."""

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).with_name("wait_ready.sh")

FAKE = """#!/usr/bin/env bash
case "$*" in
  *"rollout status"*)
    n=$(($(cat "$STATE" 2>/dev/null || echo 0) + 1)); echo "$n" > "$STATE"
    [ "$n" -gt "$STALE" ] && exit 0
    echo 'error: deployment "wl-api" exceeded its progress deadline' >&2; exit 1 ;;
  *) echo "fake: $*" ;;
esac
"""


def _run(tmp_path, stale, grace):
    fake = tmp_path / "kubectl"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    env = os.environ | {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "STATE": str(tmp_path / "calls"),
        "STALE": str(stale),
        "STALE_DEADLINE_GRACE": str(grace),
    }
    cmd = ["bash", str(SCRIPT), "wl-data", "deploy/wl-api"]
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)


def test_a_stale_deadline_error_is_retried(tmp_path):
    assert _run(tmp_path, stale=1, grace=30).returncode == 0
    assert (tmp_path / "calls").read_text().strip() == "2"


def test_a_lasting_failure_exits_1_with_diagnostics(tmp_path):
    r = _run(tmp_path, stale=99, grace=0)
    assert r.returncode == 1
    assert "NOT ready" in r.stderr and "logs -l app=wl-api" in r.stderr
