import numpy as np
import pandas as pd
import pytest
from fab_analytics import copilots, wafermap

from mcp_fab.tools import TOOL_SCHEMAS, FabServices, dispatch

ALLOW = {"authorize": lambda *_: True}


def _svc():
    rng = np.random.default_rng(0)
    df = pd.DataFrame(
        {"tool": ["A", "B"] * 30, "flag": [False, True] * 30, "y": rng.normal(85, 2, 60)}
    )
    sop = copilots.SopIndex(copilots.chunk_markdown("S", "# Clean\nwet clean etch chamber\n"))
    return FabServices(tables={"t": df}, sop_index=sop)


def test_default_policy_denies_every_tool():
    for tool, schema in TOOL_SCHEMAS.items():
        with pytest.raises(PermissionError):
            dispatch(_svc(), "fab_analyst", tool, dict.fromkeys(schema))


def test_bad_args_and_unknown_tool():
    with pytest.raises(ValueError):
        dispatch(_svc(), "a", "sop_search", {}, **ALLOW)
    with pytest.raises(KeyError):
        dispatch(_svc(), "a", "write_recipe", {}, **ALLOW)


def test_spc_and_root_cause_and_sop():
    out = dispatch(
        _svc(),
        "a",
        "spc_evaluate",
        {"values": [0.0, 1, 0, 1, 0, 1, 0, 1, 50.0], "baseline_n": 8, "rules": ["WE1"]},
        **ALLOW,
    )
    assert out["hits"][0]["index"] == 8
    rc = dispatch(
        _svc(),
        "a",
        "rank_root_causes",
        {"table": "t", "flag_col": "flag", "factors": ["tool"]},
        **ALLOW,
    )
    assert rc["status"] == "proposed_not_confirmed"
    ans = dispatch(_svc(), "a", "sop_search", {"question": "etch chamber wet clean"}, **ALLOW)
    assert not ans["refused"] and ans["citations"][0]["doc_id"] == "S"


def test_classify_needs_model_and_unknown_table_rejected():
    with pytest.raises(RuntimeError):
        dispatch(_svc(), "a", "classify_wafer_map", {"wafer_map": [[1]]}, **ALLOW)
    with pytest.raises(KeyError):
        dispatch(
            _svc(), "a", "yield_attribution",
            {"table": "nope", "yield_col": "y", "factors": []}, **ALLOW,
        )  # fmt: skip
    rng = np.random.default_rng(1)
    clf = wafermap.WaferMapClassifier().fit(
        [wafermap.synth_wafer_map(c, rng) for c in ("none", "Center") for _ in range(10)],
        ["none"] * 10 + ["Center"] * 10,
    )
    svc = FabServices(wafer_classifier=clf)
    m = wafermap.synth_wafer_map("Center", rng).tolist()
    assert dispatch(svc, "a", "classify_wafer_map", {"wafer_map": m}, **ALLOW)["label"] == "Center"
