import re

import pytest

from adapters.contract import StageResult
from wl_verify.coverage import run_coverage_loop, validate_tb

ALLOW = lambda *_: True  # noqa: E731
GOOD = 'module tb; initial begin $display("WL_TEST_PASS"); $finish; end endmodule'


def tb_with(n: int, extra: str = "") -> str:
    body = 'initial begin $display("WL_TEST_PASS"); $finish; end'
    return f"module tb; // cases={n}{extra}\n {body} endmodule"


class FakeSim:
    """Coverage = 10% per `cases=N` in the testbench, capped; `FAIL` in the tb fails the run."""

    def __init__(self, seed_fails=False, no_cov=False):
        self.runs = 0
        self.seed_fails, self.no_cov = seed_fails, no_cov

    def simulate(self, rtl, tb, cfg):
        self.runs += 1
        text = open(tb).read()
        if "FAIL" in text or (self.seed_fails and self.runs == 1):
            return StageResult(
                status="fail",
                exit_code=1,
                violations=[{"kind": "test_failed", "severity": "error", "message": "check"}],
            )
        n = int(re.search(r"cases=(\d+)", text)[1])
        metrics = {} if self.no_cov else {"coverage_pct": min(100.0, 10.0 * n)}
        holes = [{"kind": "coverage_hole", "severity": "warning", "file": "a.v", "line": 3}]
        return StageResult(status="ok", exit_code=0, metrics=metrics, violations=holes)


class Writer:
    def __init__(self, *tbs):
        self.tbs, self.calls = list(tbs), []

    def write(self, tb, sources, top, tb_top, holes, note):
        self.calls.append((tb, holes, note))
        return self.tbs.pop(0) if self.tbs else None


def go(sim, writer, tmp_path, **kw):
    kw.setdefault("target_pct", 80.0)
    return run_coverage_loop(
        sim,
        writer,
        {"a.v": "module a; endmodule"},
        tb_with(3),
        "a",
        tmp_path,
        authorize=ALLOW,
        **kw,
    )


def test_reaches_target_and_beats_seed(tmp_path):
    r = go(FakeSim(), Writer(tb_with(5), tb_with(8)), tmp_path)
    assert r["outcome"] == "met" and r["baseline_cov"] == 30.0 and r["final_cov"] == 80.0
    assert r["gain"] == 50.0 and r["attempts"] == 3
    assert r["history"][1]["accepted"] and "cases=8" in r["best_tb"]


def test_seed_already_meets_target(tmp_path):
    r = go(FakeSim(), Writer(), tmp_path, target_pct=20.0)
    assert r["outcome"] == "met" and r["attempts"] == 1 and r["gain"] == 0.0


def test_failing_candidate_is_discarded_and_coverage_never_drops(tmp_path):
    w = Writer(tb_with(9, " FAIL"), tb_with(5))
    r = go(FakeSim(), w, tmp_path, target_pct=100.0, max_attempts=3)
    assert r["final_cov"] == 50.0 and r["outcome"] == "exhausted"
    assert r["history"][1]["status"] == "fail" and not r["history"][1]["accepted"]
    assert w.calls[1][2] == "check"  # writer is told why the last candidate was rejected
    assert "FAIL" not in r["best_tb"]


def test_failing_seed_is_never_repaired(tmp_path):
    w = Writer(tb_with(9))
    r = go(FakeSim(seed_fails=True), w, tmp_path)
    assert r["outcome"] == "seed_failed" and w.calls == []


def test_stalls_when_candidates_add_nothing(tmp_path):
    r = go(FakeSim(), Writer(tb_with(3, " a"), tb_with(3, " b"), tb_with(9)), tmp_path, patience=2)
    assert r["outcome"] == "no_progress" and r["final_cov"] == 30.0


def test_repeat_proposal_is_no_progress(tmp_path):
    assert go(FakeSim(), Writer(tb_with(3)), tmp_path)["outcome"] == "no_progress"


def test_writer_with_nothing_is_bad_patch(tmp_path):
    assert go(FakeSim(), Writer(), tmp_path)["outcome"] == "bad_patch"


def test_passing_run_without_coverage_data_is_tool_error(tmp_path):
    assert go(FakeSim(no_cov=True), Writer(), tmp_path)["outcome"] == "tool_error"


def test_policy_denial_stops_before_simulating(tmp_path):
    sim = FakeSim()
    with pytest.raises(PermissionError):
        run_coverage_loop(sim, Writer(), {"a.v": "x"}, tb_with(1), "a", tmp_path)
    assert sim.runs == 0


@pytest.mark.parametrize(
    "tb",
    [
        None,
        "  ",
        "module tb; endmodule",  # no pass marker
        'module other; initial $display("WL_TEST_PASS"); endmodule',  # wrong module
        'module tb; initial begin $system("rm -rf /"); $display("WL_TEST_PASS"); end endmodule',
        "module tb; // WL_TEST_PASS\n" + "x" * 300_000 + "endmodule",
    ],
)
def test_validate_tb_rejects(tb):
    assert validate_tb(tb, "tb") is not None


def test_validate_tb_accepts_good():
    assert validate_tb(GOOD, "tb") is None


ORIG = "module a(input x, input y, output z); assign z = x & y; endmodule"


class MutSim:
    """Coverage as in FakeSim; a mutated RTL fails the run only for a testbench marked `strong`."""

    def __init__(self):
        self.runs = 0

    def simulate(self, rtl, tb, cfg):
        self.runs += 1
        text = open(tb).read()
        if open(rtl[0]).read() != ORIG and "strong" in text:
            return StageResult(
                status="fail",
                exit_code=1,
                violations=[{"kind": "test_failed", "severity": "error", "message": "caught"}],
            )
        n = int(re.search(r"cases=(\d+)", text)[1])
        return StageResult(status="ok", exit_code=0, metrics={"coverage_pct": min(100.0, 10.0 * n)})


def go_mut(sim, writer, tmp_path, seed=None, **kw):
    return run_coverage_loop(
        sim, writer, {"a.v": ORIG}, seed or tb_with(3), "a", tmp_path, authorize=ALLOW,
        target_pct=80.0, **kw,
    )  # fmt: skip


def test_mutation_is_off_by_default(tmp_path):
    sim = MutSim()
    r = go_mut(sim, Writer(tb_with(8, " strong")), tmp_path)
    assert r["mutation"] is None and sim.runs == 2


def test_mutation_scores_seed_and_final_testbench(tmp_path):
    r = go_mut(MutSim(), Writer(tb_with(8, " strong")), tmp_path, mutation_max=3)
    assert r["outcome"] == "met"
    assert r["mutation"]["seed"] == {"score": 0.0, "killed": 0, "survived": 1, "invalid": 0}
    assert r["mutation"]["final"] == {"score": 1.0, "killed": 1, "survived": 0, "invalid": 0}


def test_mutation_of_an_unchanged_testbench_is_scored_once(tmp_path):
    sim = MutSim()
    r = go_mut(sim, Writer(), tmp_path, seed=tb_with(9), mutation_max=3)
    assert r["outcome"] == "met" and r["mutation"]["final"] == r["mutation"]["seed"]
    assert sim.runs == 2  # the coverage run plus one mutant


def test_no_mutation_score_without_a_passing_seed(tmp_path):
    r = go_mut(FakeSim(seed_fails=True), Writer(), tmp_path, mutation_max=3)
+    assert r["outcome"] == "seed_failed" and r["mutation"] is None
