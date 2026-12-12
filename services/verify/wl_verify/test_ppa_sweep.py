import pytest

from adapters.contract import StageResult
from wl_verify.ppa_sweep import Budget, grid_points, pareto, sweep

ALLOW = lambda *_: True  # noqa: E731
BASE = {"design_name": "t", "clock_port": "clk", "clock_period_ns": 10.0, "core_util": 40}


class Flow:
    """Area shrinks as utilization rises; DRC appears above 60% utilization."""

    def __init__(self):
        self.synth, self.pnr = [], []

    def synthesize(self, rtl, top, cfg):
        self.synth.append(cfg["clock_period_ns"])
        return StageResult(status="ok", exit_code=0, artifacts={"netlist": "n.v"})

    def place_route(self, netlist, cfg):
        self.pnr.append(cfg)
        u = cfg["core_util"]
        drc = 3 if u > 60 else 0
        return StageResult(
            status="fail" if drc else "ok",
            exit_code=0,
            metrics={
                "area_um2": 10000.0 / u, "power_mw": 1.0, "wns_ns": 0.2, "drc_count": drc,
                "lvs_error_count": 0, "utilization": u / 100,
            },
        )  # fmt: skip


def test_picks_smallest_feasible_and_skips_drc_points():
    f = Flow()
    r = sweep(f, ["a.v"], "t", BASE, {"core_util": [30, 40, 50, 60, 70]}, authorize=ALLOW)
    assert r["best"]["core_util"] == 60 and r["stopped"] == "complete"
    assert [x["feasible"] for x in r["rows"] if x["core_util"] == 70] == [False]
    assert all(c["report_only"] for c in f.pnr)


def test_budget_caps_runs_and_synth_is_cached_per_period():
    f = Flow()
    axes = {"core_util": [30, 40, 50], "clock_period_ns": [10.0, 8.0]}
    r = sweep(f, ["a.v"], "t", BASE, axes, Budget(max_runs=4), authorize=ALLOW)
    assert r["runs"] == 4 and r["stopped"] == "budget_runs"
    assert sorted(set(f.synth)) == [8.0, 10.0] and len(f.synth) == 2


def test_wall_clock_budget():
    t = iter(range(0, 1000, 100))
    r = sweep(
        Flow(), ["a.v"], "t", BASE, {"core_util": [30, 40, 50]},
        Budget(max_seconds=150), authorize=ALLOW, clock=lambda: next(t),
    )  # fmt: skip
    assert r["stopped"] == "budget_time" and r["runs"] < 3


def test_patience_stops_when_nothing_improves():
    r = sweep(
        Flow(), ["a.v"], "t", BASE, {"core_util": [60, 40, 30, 20, 10]},
        Budget(patience=2), authorize=ALLOW,
    )  # fmt: skip
    assert r["stopped"] == "patience" and r["best"]["core_util"] == 60


def test_nearest_to_base_first_and_axis_validation():
    pts = grid_points(BASE, {"core_util": [20, 30, 40, 50, 60]})
    assert pts[0] == {"core_util": 40}
    with pytest.raises(ValueError):
        grid_points(BASE, {"RUN_LVS": [False]})


def test_pareto_front():
    rows = [
        {"feasible": True, "area_um2": 1, "power_mw": 2, "clock_period_ns": 10},
        {"feasible": True, "area_um2": 2, "power_mw": 1, "clock_period_ns": 10},
        {"feasible": True, "area_um2": 2, "power_mw": 2, "clock_period_ns": 10},
        {"feasible": False, "area_um2": 0, "power_mw": 0, "clock_period_ns": 1},
    ]
    assert len(pareto(rows)) == 2


def test_policy_denial():
    with pytest.raises(PermissionError):
        sweep(Flow(), ["a.v"], "t", BASE, {"core_util": [40]})


def test_synth_cfg_reaches_synthesis_but_the_grid_owns_the_clock():
    seen = []

    class F(Flow):
        def synthesize(self, rtl, top, cfg):
            seen.append(cfg)
            return super().synthesize(rtl, top, cfg)

    sweep(
        F(), ["a.v"], "t", BASE, {"core_util": [40]}, authorize=ALLOW,
        synth_cfg={"pdk": "sky130", "include_dirs": ["/inc"], "clock_period_ns": 99.0},
    )  # fmt: skip
    assert seen == [{"pdk": "sky130", "include_dirs": ["/inc"], "clock_period_ns": 10.0}]
