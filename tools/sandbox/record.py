"""Record the sandbox smoke run and check the sandbox sign-off (docs/runtime-escape-review.md).

    python tools/sandbox/record.py --runtime runsc --image ubuntu:24.04  # run smoke, write row
    python tools/sandbox/record.py --check                              # gate: PASS row + sign-off

`make sandbox-record RUNTIME=runsc` / `make sandbox-signoff-check`. The row is generated from the host (kernel, Docker,
runtime version, image ID), never typed by hand. The sign-off line is human-only: `Sandbox sign-off: APPROVED by <name>
on <date>`, plus one line per open finding: `Finding 6: resolved - <how>` or `Finding 6: accepted by <name> - <why>`
(6 to 9). `--check` exits 1 until a strong-runtime (runsc/kata/kata-runtime) row reads PASS, was not recorded by the
reviewer, is not newer than the sign-off date, and all of those lines exist.
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/runtime-escape-review.md"
STRONG = ("runsc", "kata", "kata-runtime")
RUNTIMES = (*STRONG, "runc")
HEADING = "## Smoke record"
SIGNED_RE = re.compile(
    r"^Sandbox sign-off: APPROVED by (?P<name>.+?) on (?P<date>\d{4}-\d{2}-\d{2})\b.*$", re.M
)
OPEN_FINDINGS = (6, 7, 8, 9)  # docs/runtime-escape-review.md: the reviewer must dispose of each


def _finding_re(n: int) -> re.Pattern[str]:
    return re.compile(rf"^Finding {n}: (?:resolved|accepted by \S.*?) +[-\u2014] +\S.*$", re.M)


COLS = 7  # date | kernel | docker | runtime + version | image | result | who


def _out(*cmd: str) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    text = (r.stdout or r.stderr).strip()
    return text.splitlines()[0].strip() if text else ""


def _cell(s: str) -> str:
    return s.replace("|", "/").strip()


def collect(runtime: str, image: str, who: str, result: str) -> str:
    tool = "kata-runtime" if runtime.startswith("kata") else runtime
    ver = _out(tool, "--version") or "version unknown"
    img_id = _out("docker", "image", "inspect", "--format", "{{.Id}}", image)
    cells = [
        dt.datetime.now(dt.UTC).strftime("%Y-%m-%d"),
        _out("uname", "-r"),
        _out("docker", "version", "--format", "{{.Server.Version}}"),
        f"{runtime} {ver}",
        f"{image} ({img_id[:19]})" if img_id else image,
        result,
        who,
    ]
    return "| " + " | ".join(_cell(c) for c in cells) + " |"


def run_smoke(runtime: str, image: str) -> int:
    env = dict(os.environ, WAFERLOOP_SANDBOX_RUNTIME=runtime, WL_SMOKE_IMAGE=image)
    env["WAFERLOOP_TENANCY"] = "multi" if runtime in STRONG else "single"
    return subprocess.run(
        ["bash", "tools/sandbox/smoke.sh"], cwd=ROOT, env=env, check=False
    ).returncode


def _section(text: str) -> tuple[int, int]:
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(HEADING))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, end


def rows(text: str) -> list[list[str]]:
    lines = text.splitlines()
    s, e = _section(text)
    out = []
    for ln in lines[s:e]:
        if ln.startswith("|") and not re.match(r"^\|\s*-{3}", ln):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if len(cells) == COLS and cells[0] != "Date":
                out.append(cells)
    return out


def add_row(text: str, row: str, runtime: str) -> str:
    """Replace the `_not run_` placeholder for this runtime if present, else append to the table."""
    lines = text.splitlines()
    s, e = _section(text)
    for i in range(s, e):
        cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
        if lines[i].startswith("|") and cells[0] == "_not run_" and cells[3:4] == [runtime]:
            lines[i] = row
            return "\n".join(lines) + "\n"
    last = max(i for i in range(s, e) if lines[i].startswith("|"))
    lines.insert(last + 1, row)
    return "\n".join(lines) + "\n"


def check(text: str) -> list[str]:
    errors = []
    passed = [
        r for r in rows(text) if r[3].split()[:1] and r[3].split()[0] in STRONG and r[5] == "PASS"
    ]
    signed = SIGNED_RE.search(text)
    reviewer = signed["name"].strip().lower() if signed else ""
    if not passed:
        errors.append("no PASS row for runsc/kata/kata-runtime in the smoke record")
    elif not any(r[1] and r[2] and "unknown" not in r[3] and "(" in r[4] for r in passed):
        errors.append("PASS row lacks kernel, Docker or runtime version, or the image ID")
    elif signed:
        # The reviewer signs a run somebody else recorded, and signs it after it happened.
        indep = [r for r in passed if r[6].strip().lower() != reviewer]
        if not indep:
            errors.append("every PASS row was recorded by the reviewer; a second person must sign")
        elif all(r[0] > signed["date"] for r in indep):
            errors.append("sign-off is dated before every PASS row it would cover")
    if not signed:
        errors.append("missing line 'Sandbox sign-off: APPROVED by <name> on <date>'")
    for n in OPEN_FINDINGS:
        if not _finding_re(n).search(text):
            errors.append(
                f"missing line 'Finding {n}: resolved - <how>' or 'accepted by <name> - <why>'"
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--runtime", choices=RUNTIMES)
    ap.add_argument("--image", default=os.environ.get("WL_SMOKE_IMAGE", "ubuntu:24.04"))
    ap.add_argument("--who", default=os.environ.get("WL_RECORDER") or getpass.getuser())
    ap.add_argument("--doc", type=Path, default=DOC)
    ap.add_argument("--emit", type=Path, help="also write the row to this file (CI artifact)")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.check:
        errors = check(a.doc.read_text())
        for e in errors:
            print(f"sandbox sign-off: {e}", file=sys.stderr)
        print("sandbox sign-off:", "NOT SIGNED OFF" if errors else "OK")
        return 1 if errors else 0
    if not a.runtime:
        ap.error("--runtime is required unless --check")
    rc = run_smoke(a.runtime, a.image)
    row = collect(a.runtime, a.image, a.who, "PASS" if rc == 0 else "FAIL")
    a.doc.write_text(add_row(a.doc.read_text(), row, a.runtime))
    if a.emit:
        a.emit.write_text(row + "\n")
    print(row)
    return rc


if __name__ == "__main__":
    sys.exit(main())
