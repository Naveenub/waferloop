"""The sandbox sign-off gate (tools/sandbox/record.py) only opens on a real strong-runtime PASS."""

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("sandbox_record", REPO / "tools/sandbox/record.py")
rec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rec)

DOC = (REPO / rec.DOC.relative_to(REPO)).read_text()
SIGN = "Sandbox sign-off: APPROVED by A. Reviewer on 2026-12-10"
PASS_ROW = (
    "| 2026-12-10 | 6.8.0 | 27.3.1 | runsc runsc version release-20261201 "
    "| ubuntu:24.04 (sha256:0123456789ab) | PASS | ci |"
)


def test_repository_is_not_signed_off_yet():
    assert rec.check(DOC), "no real strong-runtime run is recorded, the gate must be closed"


def test_runc_pass_does_not_open_the_gate():
    row = PASS_ROW.replace("runsc runsc", "runc runc")
    errors = rec.check(rec.add_row(DOC, row, "runc") + "\n" + SIGN + "\n")
    assert any("no PASS row" in e for e in errors)


def test_pass_row_without_human_signoff_stays_closed():
    errors = rec.check(rec.add_row(DOC, PASS_ROW, "runsc"))
    assert errors == ["missing line 'Sandbox sign-off: APPROVED by <name> on <date>'"]


def test_fail_row_never_opens_the_gate():
    row = PASS_ROW.replace("| PASS |", "| FAIL |")
    assert rec.check(rec.add_row(DOC, row, "runsc") + "\n" + SIGN + "\n")


def test_pass_row_and_signoff_open_the_gate_and_replace_placeholder():
    text = rec.add_row(DOC, PASS_ROW, "runsc")
    assert text.count("_not run_") == DOC.count("_not run_") - 1
    assert rec.check(text + "\n" + SIGN + "\n") == []


def test_collect_row_has_seven_cells():
    row = rec.collect("runc", "nonexistent-image:0", "tester", "PASS")
    assert len([c for c in row.strip("|").split("|")]) == rec.COLS
