import json

import pytest

from eval import p2_record as rec
from eval.p2 import aggregate

THR = {
    "fixer_closure_rate": 0.5, "min_dirty_signoff_cases": 2, "false_proofs": 0,
    "coverage_beats_baseline": True, "formal_beats_baseline": True,
}  # fmt: skip
SIGN = [
    {"name": "a", "initial_total": 10, "closed": 6},
    {"name": "b", "initial_total": 10, "closed": 5},
]
COV = [{"name": "c", "baseline_cov": 50.0, "final_cov": 80.0}]
FORMAL = [{"name": "f", "expect": "proved", "baseline": "inconclusive", "agent": "proved"}]


def report(sign=SIGN, cov=COV, mode="real", llm=True, arms=("signoff", "coverage", "formal")):
    r = {"suite": "p2", "mode": mode, "llm": llm, "thresholds": THR, "suite_sha256": "ab" * 32}
    formal = FORMAL if "formal" in arms else []
    r |= aggregate(sign, cov, formal, THR) | {"arms": list(arms)}
    r["cases"] = {"signoff": sign, "coverage": cov, "formal": formal}
    return r


def write(tmp_path, r):
    p = tmp_path / "r.json"
    p.write_text(json.dumps(r))
    return p


def test_met(tmp_path):
    out = rec.render(rec.load(write(tmp_path, report())))
    assert "11/20 = 55% over 2 dirty cases | pass" in out and out.endswith(rec.END)
    assert "MET." in rec.verdict(report())


def test_not_met_when_fixer_below_threshold():
    r = report([{"name": "a", "initial_total": 10, "closed": 2}] * 2)
    assert "NOT MET." in rec.verdict(r)


def test_dry_run_refused(tmp_path):
    with pytest.raises(ValueError, match="dry-run"):
        rec.load(write(tmp_path, report(mode="dry-run")))


def test_old_report_refused(tmp_path):
    r = report()
    del r["suite_sha256"]
    with pytest.raises(ValueError, match="not a current"):
        rec.load(write(tmp_path, r))


def test_tool_error_is_unmeasured_not_a_miss():
    r = report(SIGN + [{"name": "x", "outcome": "tool_error"}])
    assert "unmeasured" in rec.verdict(r) and "NOT MET" not in rec.verdict(r)


def test_too_few_dirty_cases_unmeasured():
    assert "unmeasured" in rec.verdict(report(SIGN[:1]))


def test_without_llm_agent_arms_unmeasured():
    r = report(cov=[], llm=False)
    c = rec.criteria(r)
    assert c["Coverage agent beats baseline"][1] is None
    assert c["Fixer closes >=50% of DRC/LVS violations"][1] is True
    assert "unmeasured" in rec.verdict(r)


def test_update_replaces_block_and_needs_markers(tmp_path):
    md = f"x\n{rec.BEGIN}\nold\n{rec.END}\ny\n"
    assert rec.update(md, "NEW") == "x\nNEW\ny\n"
    with pytest.raises(ValueError):
        rec.update("no markers", "NEW")


def test_main_writes_md(tmp_path):
    md = tmp_path / "c.md"
    md.write_text(f"{rec.BEGIN}\nold\n{rec.END}\n")
    assert rec.main([str(write(tmp_path, report())), "--md", str(md)]) == 0
    assert "old" not in md.read_text()
    assert rec.main([str(write(tmp_path, report(mode="dry-run"))), "--md", str(md)]) == 2


def test_signoff_only_records_fixer_and_marks_other_arms_not_run():
    r = report(cov=[], llm=False, arms=("signoff",))
    c = rec.criteria(r)
    assert c["Fixer closes >=50% of DRC/LVS violations"][1] is True
    assert "arm not run" in c["Coverage agent beats baseline"][0]
    assert c["Formal agent beats baseline"][1] is None and c["No false proofs"][1] is None
    out = rec.render(r)
    assert "| a | 10 | - | 6 | - |" in out  # per-case table renders even for sparse rows
    assert "unmeasured" in rec.verdict(r)
