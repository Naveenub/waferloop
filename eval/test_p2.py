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
    larger = yaml.safe_load((SUITE.parent / "p2_signoff_blocks.yaml").read_text())
    names = {b["name"] for b in smoke["blocks"] + larger["blocks"]}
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
    bad = formal(
        ("proved", "tool_error", "tool_error"), ("counterexample", "inconclusive", "counterexample")
    )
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
    assert (
        "make flow-uart_tx" in text
        and "image lacks sby" in text
        and "image lacks verilator" in text
    )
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


def test_suite_is_not_toy_sized_and_bug_cases_follow_the_dry_run_naming():
    s = load_suite(SUITE)
    assert len(s["coverage_cases"]) >= 4 and len(s["formal_cases"]) >= 7
    cex = [c for c in s["formal_cases"] if c["expect"] == "counterexample"]
    assert len(cex) >= 3 and all(c["rtl"][0].endswith("_bug.v") for c in cex)
    assert all(not c["rtl"][0].endswith("_bug.v") for c in s["formal_cases"] if c not in cex)


def test_dry_run_decides_every_formal_case_correctly(tmp_path):
    out = tmp_path / "r.json"
    assert main(["--suite", str(SUITE), "--dry-run", "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    assert all(c["agent"] == c["expect"] for c in r["cases"]["formal"])
    assert r["metrics"]["formal_wrong_verdicts"] == 0 and r["metrics"]["formal_agent_bounded"] == 0
    assert all(c["outcome"] == "met" for c in r["cases"]["coverage"])
    assert all(c["mutation"] is None for c in r["cases"]["coverage"])  # off unless --mutants


def test_dry_run_with_mutants_reports_scores_without_gating(tmp_path):
    out = tmp_path / "r.json"
    assert main(["--suite", str(SUITE), "--dry-run", "--mutants", "2", "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    m = r["cases"]["coverage"][0]["mutation"]
    assert m["seed"]["survived"] + m["seed"]["killed"] + m["seed"]["invalid"] == 2
    assert r["metrics"]["mutation_seed_mean"] == 0.0  # the dry-run simulator never fails a mutant
    assert r["passed"] is True


def test_mutation_means_need_both_scores_and_bounded_is_counted_not_decided():
    mut = {"seed": {"score": 0.25}, "final": {"score": 0.75}}
    unscored = {"seed": {"score": None}, "final": {"score": None}}
    rows = cov((50, 80), (50, 80))
    rows[0]["mutation"], rows[1]["mutation"] = mut, unscored
    f = formal(("proved", "inconclusive", "proved"), ("counterexample", "inconclusive", "bounded"))
    r = aggregate(sign((10, 9), (10, 9)), rows, f, THR)
    m = r["metrics"]
    assert m["mutation_seed_mean"] == 0.25 and m["mutation_agent_mean"] == 0.75
    assert m["formal_agent_bounded"] == 1 and m["formal_agent_decided"] == 1
    assert m["formal_wrong_verdicts"] == 0 and m["false_proofs"] == 0
    assert (
        aggregate(sign((10, 9), (10, 9)), cov((50, 80)), f, THR)["metrics"]["mutation_agent_mean"]
        is None
    )


def test_only_signoff_runs_just_the_fixer_arm(tmp_path):
    out = tmp_path / "r.json"
    assert main(["--suite", str(SUITE), "--dry-run", "--only", "signoff", "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    assert r["arms"] == ["signoff"] and r["cases"]["coverage"] == [] and r["cases"]["formal"] == []
    assert r["passed"] is True and r["metrics"]["fixer_closure_rate"] >= 0.5
    assert all(
        "confirmed" in c for c in r["cases"]["signoff"]
    )  # partial closures count unconfirmed


def test_signoff_only_preflight_does_not_demand_sby_or_verilator(tmp_path, monkeypatch):
    import eval.p2 as p2

    suite = load_suite(SUITE)
    monkeypatch.setattr(p2, "BLOCK_SRC", str(tmp_path / "{block}/src"))
    for case in suite["signoff_cases"]:
        for f in p2._block_rtl(case["block"])[0]:
            Path(f).parent.mkdir(parents=True, exist_ok=True)
            Path(f).write_text("module m; endmodule")

    class Probe(_Backend):
        def __init__(self):
            super().__init__("")
            self.argv = None
            run = self.runner.run

            def spy(argv, *a):
                self.argv = argv
                return run(argv, *a)

            self.runner.run = spy

    b = Probe()
    assert preflight(suite, b, ("signoff",)) == []
    assert "magic" in b.argv[-1] and "sby" not in b.argv[-1] and "verilator" not in b.argv[-1]
