import json
from pathlib import Path

import pytest
import yaml

from eval.p2 import aggregate, load_suite, main, preflight

SUITE = Path(__file__).parent / "suites" / "p2_verify_signoff.yaml"
THR = {
    "fixer_closure_rate": 0.5, "min_dirty_signoff_cases": 2, "false_proofs": 0,
    "coverage_beats_baseline": True, "formal_beats_baseline": True,
}  # fmt: skip


def sign(*pairs):
    return [{"name": f"c{i}", "initial_total": a, "closed": c} for i, (a, c) in enumerate(pairs)]


def cov(*pairs):
    return [{"name": f"c{i}", "baseline_cov": b, "final_cov": f} for i, (b, f) in enumerate(pairs)]


def formal(*rows):
    return [
        {"name": f"f{i}", "expect": e, "baseline": b, "agent": a}
        for i, (e, b, a) in enumerate(rows)
    ]


GOOD_F = formal(
    ("proved", "inconclusive", "proved"), ("counterexample", "counterexample", "counterexample")
)


def test_suite_loads_and_references_real_files():
    s = load_suite(SUITE)
    root = SUITE.parents[2]
    for c in s["coverage_cases"]:
        assert all((root / p).is_file() for p in [*c["rtl"], c["tb"]])
    for c in s["formal_cases"]:
        assert all((root / p).is_file() for p in [*c["rtl"], c["props"]])
    smoke = yaml.safe_load((SUITE.parent / "rtl_to_gds_smoke.yaml").read_text())
    names = {b["name"] for b in smoke["blocks"]}
    assert {c["block"] for c in s["signoff_cases"]} <= names
    assert len(s["signoff_cases"]) >= s["thresholds"]["min_dirty_signoff_cases"]


def test_all_gates_pass():
    r = aggregate(sign((10, 6), (10, 4)), cov((50, 80)), GOOD_F, THR)
    assert r["passed"] and r["metrics"]["fixer_closure_rate"] == 0.5


def test_closure_rate_is_violation_weighted_and_ignores_clean_cases():
    r = aggregate(sign((100, 40), (2, 2), (0, 0)), cov((50, 80)), GOOD_F, THR)
    assert r["metrics"]["fixer_closure_rate"] == pytest.approx(42 / 102)
    assert r["metrics"]["signoff_dirty_cases"] == 2 and not r["gates"]["fixer_closure_rate"]


def test_nothing_dirty_cannot_pass():
    r = aggregate(sign((0, 0), (0, 0)), cov((50, 80)), GOOD_F, THR)
    assert r["metrics"]["fixer_closure_rate"] is None and not r["gates"]["fixer_closure_rate"]


def test_too_few_dirty_cases_cannot_pass():
    assert not aggregate(sign((10, 10)), cov((50, 80)), GOOD_F, THR)["gates"]["fixer_closure_rate"]


@pytest.mark.parametrize("pairs", [[(50, 50)], [(50, 80), (60, 55)], []])
def test_coverage_gate_needs_real_improvement_and_no_regression(pairs):
    assert not aggregate(sign((10, 9), (10, 9)), cov(*pairs), GOOD_F, THR)["gates"][
        "coverage_beats_baseline"
    ]


def test_formal_gate_needs_more_decided_than_baseline():
    same = formal(("proved", "proved", "proved"))
    assert not aggregate(sign((10, 9), (10, 9)), cov((1, 2)), same, THR)["gates"][
        "formal_beats_baseline"
    ]


def test_wrong_verdict_and_false_proof_fail_hard():
    bad = formal(("counterexample", "inconclusive", "proved"), ("proved", "inconclusive", "proved"))
    r = aggregate(sign((10, 9), (10, 9)), cov((1, 2)), bad, THR)
    m = r["metrics"]
    assert m["false_proofs"] == 1 and m["formal_wrong_verdicts"] == 1
    assert not r["gates"]["false_proofs"] and not r["gates"]["formal_beats_baseline"]


def test_dry_run_exercises_every_loop(tmp_path, capsys):
    out = tmp_path / "r.json"
    assert main(["--suite", str(SUITE), "--dry-run", "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    assert r["mode"] == "dry-run" and r["passed"] is True
    assert all(o["attempts"] > 1 and o["closed"] > 0 for o in r["cases"]["signoff"])
    assert r["metrics"]["fixer_closure_rate"] >= 0.5
    assert r["cases"]["formal"][2]["baseline"] == "inconclusive"
    assert r["cases"]["formal"][2]["agent"] == "proved"
    assert r["metrics"]["false_proofs"] == 0


def test_tool_error_is_a_failed_gate_not_an_undecided_verdict():
    bad = formal(("proved", "tool_error", "tool_error"), ("counterexample", "inconclusive", "counterexample"))
    r = aggregate(sign((10, 9), (10, 9)), cov((50, 80)), bad, THR)
    assert r["metrics"]["tool_errors"] == 2 and not r["gates"]["no_tool_errors"] and not r["passed"]
    assert aggregate(sign((10, 9), (10, 9)), cov((50, 80)), GOOD_F, THR)["gates"]["no_tool_errors"]


class _Runner:
    def __init__(self, log, code=0):
        self.log, self.code = log, code

    def run(self, argv, workdir, timeout_s, log_name):
        (workdir / log_name).write_text(self.log)
        from adapters.open.runner import RunOutcome

        return RunOutcome(exit_code=self.code)


class _Backend:
    def __init__(self, log="", code=0):
        self.runner = _Runner(log, code)


def test_preflight_reports_missing_sby_sources_and_unstartable_image(tmp_path, monkeypatch):
    import eval.p2 as p2

    suite = load_suite(SUITE)
    monkeypatch.setattr(p2, "BLOCK_SRC", str(tmp_path / "{block}/src"))  # nothing fetched yet
    probs = preflight(suite, _Backend("MISSING:sby\nMISSING:verilator\n"))
    text = "\n".join(probs)
    assert "make flow-uart_tx" in text and "image lacks sby" in text and "image lacks verilator" in text
    assert any("cannot be started" in x for x in preflight(suite, _Backend("", 127)))


def test_preflight_clean_when_tools_and_sources_exist(tmp_path, monkeypatch):
    import eval.p2 as p2

    suite = load_suite(SUITE)
    monkeypatch.setattr(p2, "BLOCK_SRC", str(tmp_path / "{block}/src"))
    for case in suite["signoff_cases"]:
        rtl, _ = p2._block_rtl(case["block"])
        for f in rtl:
            Path(f).parent.mkdir(parents=True, exist_ok=True)
            Path(f).write_text("module m; endmodule")
    assert preflight(suite, _Backend("")) == []
