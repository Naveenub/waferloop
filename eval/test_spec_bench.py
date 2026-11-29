import shutil
import subprocess
from pathlib import Path

import pytest

from adapters.contract import StageResult
from agents.testbench.mutation import mutation_score
from eval import spec_bench

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "eval/suites/p1_spec_to_rtl.yaml"
needs_verilator = pytest.mark.skipif(shutil.which("verilator") is None, reason="no verilator")


class LocalVerilator:
    """Just enough of FlowBackend to score cases without the docker tool image."""

    def __init__(self, work: Path):
        self.work, self.n = work, 0

    def _run(self, cmd):
        return subprocess.run(cmd, capture_output=True, text=True, timeout=120)

    def lint(self, rtl, top, cfg):
        r = self._run(["verilator", "--lint-only", "-Wno-fatal", "--top-module", top, *rtl])
        bad = r.returncode != 0
        v = [{"kind": "lint_error", "severity": "error", "file": "-", "message": r.stderr[:200]}]
        return StageResult(
            status="fail" if bad else "ok", exit_code=r.returncode, violations=v if bad else []
        )

    def simulate(self, rtl, tb, cfg):
        self.n += 1
        d = self.work / f"sim{self.n}"
        b = self._run(
            ["verilator", "--binary", "--timing", "--assert", "-Wno-fatal", "--top-module", "tb",
             "--Mdir", str(d), "-o", "sim", *rtl, tb]
        )  # fmt: skip
        if b.returncode != 0:
            v = [{"kind": "sim_build_error", "severity": "error", "message": b.stderr[:200]}]
            return StageResult(status="fail", exit_code=b.returncode, violations=v)
        r = self._run([str(d / "sim")])
        ok = r.returncode == 0 and "TEST PASSED" in r.stdout and "FAIL:" not in r.stdout
        v = [] if ok else [{"kind": "test_failed", "severity": "error", "message": r.stdout[-200:]}]
        return StageResult(status="ok" if ok else "fail", exit_code=r.returncode, violations=v)


def cases():
    return spec_bench.load_suite(SUITE)["cases"]


def test_shipped_suite_is_valid():
    cfg = spec_bench.load_suite(SUITE)
    assert spec_bench.validate_suite(cfg, ROOT) == []
    assert len(cfg["cases"]) >= 6 and 0 < cfg["threshold"] <= 1


def test_validate_suite_flags_bad_cases():
    cfg = spec_bench.load_suite(SUITE)
    bad = cfg["cases"][0]
    cfg["cases"] = [
        {**bad, "spec": {**bad["spec"], "ports": []}},
        {**bad, "name": "x", "ref_tb": "nope.sv"},
        {**bad, "name": "x"},
    ]
    problems = " | ".join(spec_bench.validate_suite(cfg, ROOT))
    assert "bad spec" in problems and "missing ref_tb" in problems and "duplicate" in problems


def test_dry_run_and_missing_gateway(monkeypatch, capsys):
    monkeypatch.delenv("WL_GATEWAY_URL", raising=False)
    assert spec_bench.run(SUITE, dry_run=True) == 0
    assert spec_bench.run(SUITE) == 2  # a model is the thing under test; no silent baseline


@needs_verilator
@pytest.mark.parametrize("case", cases(), ids=lambda c: c["name"])
def test_reference_tb_passes_golden_and_kills_mutants(case, tmp_path):
    be = LocalVerilator(tmp_path)
    r = spec_bench.run_case(
        case, be, spec_bench.golden_complete(case, ROOT), spec_bench._NoFix(), tmp_path / "w",
        root=ROOT,
    )  # fmt: skip
    assert (r.lint_ok, r.ref_pass) == (True, True), r.stop_reason
    golden = {Path(case["golden"]).name: (ROOT / case["golden"]).read_text()}
    ms = mutation_score(
        be, golden, str(ROOT / case["ref_tb"]), tmp_path / "m", {}, lambda *a: True, max_mutants=8
    )
    assert ms.score is not None and ms.score >= 0.6, ms.survivors


@needs_verilator
def test_wrong_rtl_fails_reference_tb_and_cost_is_recorded(tmp_path):
    case = next(c for c in cases() if c["name"] == "counter4")
    wrong = "module counter4(input clk, input rst_n, input en, output reg [3:0] q);\nendmodule\n"

    class M:
        usd, unpriced_calls = 0.0, 0

    def complete(prompt):
        M.usd += 0.5
        return f"```verilog\n// file: counter4.v\n{wrong}\n```"

    r = spec_bench.run_case(
        case, LocalVerilator(tmp_path), complete, spec_bench._NoFix(), tmp_path / "w", M, ROOT
    )
    assert r.lint_ok and not r.ref_pass and r.stop_reason == "ref_tb_fail"
    assert r.cost_usd == pytest.approx(0.5)
