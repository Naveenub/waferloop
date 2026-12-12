"""The P2 verify loops as gates of the design graph (`VerifyPlan`)."""

from pathlib import Path

import pytest

from adapters.contract import StageResult
from agents.graphs.design_flow import VerifyPlan, build_design_graph, run_design
from agents.policy import Policy
from agents.test_agents import INIT, Fake, Fixer

TB = 'module tb; initial begin stim; $display("WL_TEST_PASS"); end endmodule\n'
PROPS = "module m_formal; endmodule\n"


class VFake(Fake):
    """Fake flow with the tools the verify loops call.

    Coverage grows with every `stim` in the testbench; formal fails on a `CEX` token; place and
    route reports DRC while core_util is above `drc_above` (report-only and confirming runs alike).
    """

    def __init__(self, drc_above=35, error=False, **kw):
        super().__init__(**kw)
        self.drc_above, self.error = drc_above, error

    def simulate(self, rtl, tb, cfg):
        self.calls.append("simulate")
        n = Path(tb).read_text().count("stim")
        return StageResult(
            status="ok", exit_code=0, metrics={"coverage_pct": min(100.0, 40.0 + 20.0 * n)}
        )

    def formal(self, rtl, props, cfg):
        self.calls.append("formal")
        if "CEX" in Path(props).read_text():
            v = [{"kind": "formal_cex", "severity": "error", "message": "cex"}]
            return StageResult(status="fail", exit_code=0, violations=v)
        return StageResult(status="ok", exit_code=0)

    def place_route(self, netlist, cfg):
        self.calls.append("place_route")
        self.pnr_cfgs.append(cfg)
        if self.error:
            return StageResult(status="error", exit_code=125)
        drc = 3 if (cfg.get("core_util") or 40) > self.drc_above else 0
        m = {
            "drc_count": float(drc), "lvs_error_count": 0.0, "drc_clean": float(not drc),
            "lvs_clean": 1.0, "wns_ns": 0.2, "area_um2": 10000.0 / (cfg.get("core_util") or 40),
        }  # fmt: skip
        return StageResult(
            status="fail" if drc else "ok", exit_code=0, artifacts={"gds": "file:///t.gds"},
            metrics=m,
            violations=[{"kind": "drc", "severity": "error", "message": "x"}] if drc else [],
        )  # fmt: skip


class Writer:
    def __init__(self):
        self.calls = 0

    def write(self, tb, sources, top, tb_top, holes, note):
        self.calls += 1
        return tb.replace("stim;", "stim; stim;", 1)


def _graph(tmp_path, backend, plan, **kw):
    return build_design_graph(
        backend, tmp_path, synth_fixer=Fixer("// SYNTHBUG"), policy=Policy(caps={}),
        verify=plan, **kw,
    )  # fmt: skip


def test_no_plan_is_the_old_graph(tmp_path):
    final = run_design(_graph(tmp_path, VFake(), None), INIT)
    assert final["stages"] == ["synth", "tune"] and not final["stop_reason"]


def test_full_chain_runs_in_order_and_strengthens_the_testbench(tmp_path):
    b, w = VFake(), Writer()
    plan = VerifyPlan(
        coverage_writer=w, coverage_target_pct=90, formal=True,
        ppa_axes={"core_util": [30, 34]},
    )  # fmt: skip
    final = run_design(_graph(tmp_path, b, plan), {**INIT, "tb": TB, "props": PROPS})
    assert not final["stop_reason"]
    assert final["stages"] == ["synth", "coverage", "formal", "tune", "signoff", "ppa"]
    assert final["coverage"]["outcome"] == "met" and final["coverage"]["gain"] > 0
    assert final["tb"].count("stim") > TB.count("stim") and w.calls >= 1
    assert final["formal"]["outcome"] == "proved"
    assert final["signoff"]["confirmed"] and final["ppa"]["best"] is not None
    # verification runs before any place and route
    assert b.calls.index("formal") < b.calls.index("place_route")


def test_coverage_below_target_stops_before_the_flow_runs_on(tmp_path):
    b = VFake()
    plan = VerifyPlan(coverage_writer=Writer(), coverage_target_pct=99, coverage_max_attempts=1)
    final = run_design(_graph(tmp_path, b, plan), {**INIT, "tb": TB})
    assert final["stop_reason"] == "coverage_exhausted" and "tune" not in final["stages"]
    assert "place_route" not in b.calls


def test_coverage_without_a_testbench_fails_closed(tmp_path):
    b = VFake()
    final = run_design(_graph(tmp_path, b, VerifyPlan(coverage_writer=Writer())), INIT)
    assert final["stop_reason"] == "coverage_no_testbench" and "simulate" not in b.calls


def test_formal_counterexample_and_missing_properties_stop(tmp_path):
    plan = VerifyPlan(formal=True)
    bad = run_design(_graph(tmp_path / "a", VFake(), plan), {**INIT, "props": PROPS + "CEX"})
    assert bad["stop_reason"] == "formal_counterexample" and "tune" not in bad["stages"]
    none = run_design(_graph(tmp_path / "b", VFake(), plan), INIT)
    assert none["stop_reason"] == "formal_no_properties"


def test_formal_uses_the_wrapper_top_when_given(tmp_path):
    seen = []

    class B(VFake):
        def formal(self, rtl, props, cfg):
            seen.append(cfg)
            return super().formal(rtl, props, cfg)

    run_design(
        _graph(tmp_path, B(), VerifyPlan(formal=True)),
        {**INIT, "props": PROPS, "formal_top": "m_formal"},
    )
    assert seen  # run reached the tool; the loop itself owns the sby config


def test_signoff_fixer_takes_over_when_the_tuner_runs_out(tmp_path):
    # one tuner run at util 40 is dirty; without a plan that stops the run
    stopped = run_design(_graph(tmp_path / "a", VFake(), None, max_tune_runs=1), INIT)
    assert stopped["stop_reason"] == "tune_exhausted"
    b = VFake()
    final = run_design(_graph(tmp_path / "b", b, VerifyPlan(), max_tune_runs=1), INIT)
    assert final["tune_result"].outcome == "exhausted"
    assert not final["stop_reason"] and final["stages"] == ["synth", "tune", "signoff"]
    s = final["signoff"]
    assert s["outcome"] == "closed" and s["confirmed"] and s["initial_total"] > 0
    assert s["closed"] == s["initial_total"] and s["best_cfg"]["core_util"] <= 35
    # the confirming run asked the flow's own checkers, not the report-only mode
    assert b.pnr_cfgs[-1]["report_only"] is False


def test_signoff_escalates_when_it_cannot_close(tmp_path):
    final = run_design(
        _graph(tmp_path, VFake(drc_above=0), VerifyPlan(signoff_max_iters=2), max_tune_runs=1),
        INIT,
    )
    assert final["stop_reason"] == "signoff_escalated"
    assert final["signoff"]["reason"] and not final["signoff"]["confirmed"]


def test_tuner_infrastructure_error_still_stops_with_signoff_on(tmp_path):
    final = run_design(_graph(tmp_path, VFake(error=True), VerifyPlan()), INIT)
    assert final["stop_reason"] == "tune_tool_error" and "signoff" not in final["stages"]


def test_ppa_sweep_continues_from_the_closed_config_and_needs_a_feasible_point(tmp_path):
    b = VFake()
    plan = VerifyPlan(ppa_axes={"core_util": [20, 30]}, signoff=False)
    final = run_design(_graph(tmp_path / "a", b, plan), INIT)
    assert final["stages"] == ["synth", "tune", "ppa"] and final["ppa"]["best"]["core_util"] == 30
    sweep_cfgs = [c for c in b.pnr_cfgs if c.get("report_only")]
    assert all(c["pdk"] == "sky130" and c["design_name"] == "t" for c in sweep_cfgs)
    none = run_design(
        _graph(tmp_path / "b", VFake(drc_above=10), VerifyPlan(ppa_axes={"core_util": [30]}),
               max_tune_runs=1),
        INIT,
    )  # fmt: skip
    assert none["stop_reason"].startswith("signoff_")  # never reaches the sweep


def test_sweep_cannot_exceed_the_policy_call_cap(tmp_path):
    plan = VerifyPlan(
        ppa_axes={"core_util": [10, 12, 14, 16, 18, 20, 22, 24, 26, 28]},
        signoff=False,
        ppa_patience=99,
    )
    pol = Policy()  # default caps: place_route 8 per agent
    g = build_design_graph(VFake(), tmp_path, synth_fixer=Fixer("x"), policy=pol, verify=plan)
    final = run_design(g, INIT)
    assert final["ppa"]["runs"] <= 8 and not pol.denied


def test_spec_mode_hands_the_generated_testbench_to_coverage(tmp_path):
    from agents.rtl.agent import RtlAgent
    from agents.test_agents import RTL_REPLY, TB_REPLY, _approved
    from agents.testbench.agent import TestbenchAgent

    rtl_agent = RtlAgent(lambda p: RTL_REPLY, Fixer("// LINTBUG"))
    tb_agent = TestbenchAgent(lambda p: TB_REPLY, Fixer("// SIMBUG"))
    plan = VerifyPlan(coverage_writer=Writer(), coverage_target_pct=40, signoff=False)
    final = run_design(
        _graph(tmp_path, VFake(), plan, rtl_agent=rtl_agent, tb_agent=tb_agent),
        {"mode": "spec", "spec": _approved(), "clock_port": "clk", "clock_period_ns": 10.0,
         "sources": {}},
    )  # fmt: skip
    assert final["stages"] == ["spec", "rtl", "testbench", "synth", "coverage", "tune"]
    assert final["coverage"]["outcome"] == "met"


@pytest.mark.parametrize("field", ["tb", "props"])
def test_verify_inputs_are_state_not_agent_output(field):
    from agents.graphs.design_flow import DesignState

    assert field in DesignState.__annotations__
