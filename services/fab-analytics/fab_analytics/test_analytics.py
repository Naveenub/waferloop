from datetime import UTC, datetime
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from fab_ingest import MemorySink, ingest
from fab_ingest.sim import TENANT_ID, Fault, equipment_ids, simulate_line

from fab_analytics import copilots, excursion, fdc, spc, twin, wafermap
from fab_analytics.tables import build_wafer_table


# ---- SPC
def test_limits_and_wei_rule1():
    base = np.random.default_rng(10).normal(100, 1, 200)
    lim = spc.limits_from_baseline(base)
    assert abs(lim.cl - 100) < 0.3 and abs(lim.sigma - 1) < 0.2
    x = np.append(base[:20], 110.0)
    assert any(h.rule == "WE1" and h.index == 20 for h in spc.evaluate(x, lim))


def test_run_rule_and_trend_rule():
    lim = spc.Limits(0, 1)
    assert [h.index for h in spc.evaluate(np.full(10, 0.2), lim, ("WE4",))] == [7, 8, 9]
    assert spc.evaluate(np.arange(7.0) * 0.1, lim, ("N5",))[0].index == 5


def test_unknown_rule_and_short_baseline_rejected():
    with pytest.raises(ValueError):
        spc.evaluate(np.zeros(3), spc.Limits(0, 1), ("X9",))
    with pytest.raises(ValueError):
        spc.limits_from_baseline(np.arange(3.0))


def test_cusum_finds_small_shift_and_locates_start():
    rng = np.random.default_rng(20)
    x = np.concatenate([rng.normal(0, 1, 50), rng.normal(1.5, 1, 50)])
    alarm, start = spc.cusum_alarm(x, spc.Limits(0, 1))
    assert 50 <= alarm <= 65 and 44 <= start <= 56
    assert spc.cusum_alarm(np.zeros(50), spc.Limits(0, 1)) is None


# ---- FDC
def _fdc_data(n=300, m=12):
    rng = np.random.default_rng(30)
    latent = rng.normal(size=(n, 3))
    load = rng.normal(size=(3, m))
    return pd.DataFrame(latent @ load + 0.1 * rng.normal(size=(n, m)), columns=list("abcdefghijkl"))


def test_fdc_flags_fault_and_ranks_culprit_variable():
    x = _fdc_data()
    model = fdc.FdcModel().fit(x.iloc[:200])
    test = x.iloc[200:].copy()
    assert model.score(test).alarm.mean() < 0.1
    bad = test.iloc[:5].copy()
    bad["f"] += 8.0
    s = model.score(bad)
    assert s.alarm.all()
    assert model.contributions(bad, 0, top=1)[0][0] == "f"


def test_fdc_exceedance_score_flags_fault_and_ignores_missing():
    x = _fdc_data()
    model = fdc.FdcModel().fit(x.iloc[:200])
    test = x.iloc[200:].copy()
    assert model.score(test).exceed.mean() < model.exceed_limit_ + 0.05
    bad = test.iloc[:5].copy()
    bad[["a", "b", "c", "d"]] += 20.0
    s = model.score(bad)
    assert (s.exceed > s.exceed_limit).all()
    assert (s.exceed >= 4 / 12 - 1e-9).all()
    blank = test.iloc[:3].copy()
    blank[:] = np.nan  # a missing value is not an exceedance
    assert (model.score(blank).exceed == 0).all()


def test_fdc_reports_when_component_cap_made_var_explained_moot():
    x = _fdc_data()
    assert not fdc.FdcModel(var_explained=0.9).fit(x).capped_
    noise = pd.DataFrame(np.random.default_rng(3).normal(size=(200, 60)))
    noise.columns = [f"n{i}" for i in range(60)]
    assert fdc.FdcModel(var_explained=0.95, max_components=5).fit(noise).capped_


def test_fdc_handles_nan_and_constant_columns():
    x = _fdc_data()
    x["const"] = 1.0
    x.loc[::7, "c"] = np.nan
    model = fdc.FdcModel().fit(x)
    assert "const" not in model.columns_
    assert np.isfinite(model.score(x).t2).all()


def test_fdc_needs_enough_data():
    with pytest.raises(ValueError):
        fdc.FdcModel().fit(_fdc_data(n=5))


# ---- wafer map
def test_wafermap_classifier_on_synthetic_patterns():
    rng = np.random.default_rng(1)
    tr_m, tr_y, te_m, te_y = [], [], [], []
    for cls in wafermap.CLASSES:
        for i in range(60):
            m = wafermap.synth_wafer_map(cls, rng)
            (tr_m if i < 40 else te_m).append(m)
            (tr_y if i < 40 else te_y).append(cls)
    clf = wafermap.WaferMapClassifier().fit(tr_m, tr_y)
    acc = np.mean([p == t for p, t in zip(clf.predict(te_m), te_y, strict=True)])
    assert acc >= 0.85, acc


def test_wafermap_features_fixed_length_and_empty_map_rejected():
    rng = np.random.default_rng(2)
    n = {len(wafermap.features(wafermap.synth_wafer_map(c, rng))) for c in wafermap.CLASSES}
    assert n == {13}
    with pytest.raises(ValueError):
        wafermap.features(np.zeros((5, 5)))


# ---- twin
CFG = twin.TwinConfig(
    route=("a", "b"),
    stations={"a": twin.Station(1, 8.0), "b": twin.Station(2, 14.0)},
    interarrival_min=10.0,
    hot_lot_fraction=0.2,
)


def test_twin_deterministic_and_utilization_sane():
    r1, r2 = twin.simulate(CFG, 300, seed=3), twin.simulate(CFG, 300, seed=3)
    assert r1 == r2
    assert all(0 < u < 1.05 for u in r1.utilization.values())


def test_priority_dispatch_speeds_hot_lots():
    fifo = twin.simulate(CFG, 600, "fifo", seed=5)
    prio = twin.simulate(CFG, 600, "priority", seed=5)
    assert prio.hot_cycle_mean_min < fifo.hot_cycle_mean_min
    with pytest.raises(ValueError):
        twin.simulate(CFG, 10, "random")


def test_fit_process_times():
    rows = [{"step": "etch", "ts_in": "2026-11-01T06:00:00Z", "ts_out": "2026-11-01T06:04:00Z"}]
    assert twin.fit_process_times(rows) == {"etch": 4.0}


# ---- end to end: sim -> ingest -> table -> SPC -> commonality
def _scenario():
    fault = Fault("ETCH-02", "B", start_wafer=60)
    out = simulate_line(n_lots=40, wafers_per_lot=5, fault=fault, seed=11)
    sink = MemorySink()
    ingest(out.messages, out.measurements, sink, TENANT_ID, equipment_ids())
    return fault, build_wafer_table(sink.topics)


def test_wafer_table_shape():
    _, t = _scenario()
    assert len(t) == 200 and {"CD_nm", "rf_power_W", "etch_tool"} <= set(t.columns)


def test_spc_detects_and_commonality_names_the_chamber():
    fault, t = _scenario()
    base = t["CD_nm"].to_numpy()[:50]
    lim = spc.limits_from_baseline(base)
    hits = spc.evaluate(t["CD_nm"].to_numpy(), lim)
    assert hits and min(h.index for h in hits) >= 55  # no alarms before the fault (idx 60 wafers)
    t["flag"] = (t["CD_nm"] - lim.cl).abs() > 3 * lim.sigma
    hyps = excursion.rank_commonality(t, "flag", ["etch_tool", "litho_tool", "dep_tool"])
    assert hyps[0].factor == "etch_tool" and hyps[0].level.endswith("/B")
    assert hyps[0].p_adjusted < 0.01


def test_fdc_alarms_on_faulted_etch_wafers():
    fault, t = _scenario()
    cols = ["rf_power_W", "CD_nm"]
    good = t[cols].iloc[:50]
    m = fdc.FdcModel(var_explained=0.5).fit(good)
    late = t[cols].iloc[150:]
    bad_rows = late.index[late["CD_nm"] > 102.5]
    sub = t.loc[bad_rows, cols].reset_index(drop=True)
    assert m.score(sub).alarm.mean() > 0.5


# ---- excursion lifecycle
def _rec_with_hyps():
    rec = excursion.open_excursion(uuid4(), datetime(2026, 11, 3, tzinfo=UTC))
    h = excursion.Hypothesis(
        factor="etch_tool", level="x/B", flagged_in_level=9, n_level=10, flag_rate_level=0.9,
        flag_rate_rest=0.0, p_value=1e-6, p_adjusted=1e-5, evidence="e",
    )  # fmt: skip
    return excursion.attach_hypotheses(rec, [h])


def test_confirmation_requires_human_and_right_state():
    rec = _rec_with_hyps()
    assert rec.status == "hypotheses_ready" and rec.confirmed_by is None
    with pytest.raises(PermissionError):
        excursion.confirm(rec, "  ", 0)
    with pytest.raises(ValueError):
        excursion.confirm(excursion.open_excursion(uuid4(), rec.detected_at), "ann", 0)
    done = excursion.confirm(rec, "ann", 0)
    assert done.status == "confirmed" and done.confirmed_by == "ann"
    assert excursion.confirm(rec, "ann", None).status == "rejected"
    with pytest.raises(IndexError):
        excursion.confirm(rec, "ann", 3)


def test_commonality_degenerate_inputs():
    df = pd.DataFrame({"flag": [False] * 10, "t": ["a"] * 10})
    assert excursion.rank_commonality(df, "flag", ["t"]) == []


# ---- copilots
def test_yield_attribution_ranks_bad_tool_with_uncertainty():
    rng = np.random.default_rng(4)
    tool = np.array(["A", "B"] * 100)
    y = np.where(tool == "B", 80.0, 90.0) + rng.normal(0, 2, 200)
    items = copilots.attribute_yield_loss(pd.DataFrame({"tool": tool, "y": y}), "y", ["tool"])
    assert items[0].level == "B" and items[0].ci_low < items[0].loss_pts < items[0].ci_high
    assert 3.5 < items[0].loss_pts < 6.5


SOP = """# Chamber wet clean
Perform a wet clean of the etch chamber every 500 RF hours using isopropyl alcohol.
# Lot hold
Place the lot on hold when CD exceeds the control limit and notify the process engineer.
"""


def test_sop_cites_and_refuses():
    idx = copilots.SopIndex(copilots.chunk_markdown("SOP-12", SOP))
    a = idx.answer("how often should the etch chamber be cleaned")
    assert not a.refused and a.citations[0].section == "Chamber wet clean"
    r = idx.answer("what is the cafeteria menu")
    assert r.refused and not r.citations
