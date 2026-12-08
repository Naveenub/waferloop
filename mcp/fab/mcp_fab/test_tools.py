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


def test_server_authorizer_is_default_deny_and_pinned():
    from mcp_fab.policy import POLICY, pinned_agent, pinned_authorizer

    auth = pinned_authorizer("sop_copilot")
    svc = _svc()
    spc_args = dict.fromkeys(TOOL_SCHEMAS["spc_evaluate"])
    ok = dispatch(svc, "sop_copilot", "sop_search", {"question": "etch chamber wet clean"}, auth)
    assert not ok["refused"]
    # tool outside this agent's list
    with pytest.raises(PermissionError):
        dispatch(svc, "sop_copilot", "spc_evaluate", spc_args, auth)
    # request body claims a different (more privileged) agent: refused, identity is pinned
    with pytest.raises(PermissionError):
        dispatch(svc, "fab_analyst", "spc_evaluate", spc_args, auth)
    # unlisted tool is denied for every agent
    for agent in POLICY:
        assert not pinned_authorizer(agent)(agent, "classify_wafer_map", {})
    # server refuses to start without a valid identity
    with pytest.raises(RuntimeError):
        pinned_agent({})
    with pytest.raises(RuntimeError):
        pinned_agent({"WL_MCP_AGENT": "root"})
    assert pinned_agent({"WL_MCP_AGENT": "yield_copilot"}) == "yield_copilot"


def test_server_module_has_no_allow_all_hook():
    import inspect

    from mcp_fab import server

    assert "lambda *_: True" not in inspect.getsource(server)


def test_pentest_hostile_arguments_are_value_errors_not_crashes():
    """PT-08: unhashable/huge/non-finite arguments reached pandas/numpy unchecked."""
    big = [0.0] * 100_001
    for tool, args in (
        ("rank_root_causes", {"table": ["t"], "flag_col": "f", "factors": ["x"]}),
        ("rank_root_causes", {"table": {"a": 1}, "flag_col": "f", "factors": ["x"]}),
        ("spc_evaluate", {"values": big, "baseline_n": 10, "rules": ["r1"]}),
        ("spc_evaluate", {"values": [1.0, float("nan")], "baseline_n": 8, "rules": ["r1"]}),
        ("spc_evaluate", {"values": [1.0] * 20, "baseline_n": True, "rules": ["r1"]}),
        ("spc_evaluate", {"values": [1.0] * 20, "baseline_n": 8, "rules": "r1"}),
        ("sop_search", {"question": "x" * 5000}),
    ):
        with pytest.raises(ValueError):
            dispatch(_svc(), "a", tool, args, **ALLOW)
    with pytest.raises(ValueError):
        dispatch(_svc(), "a", "sop_search", ["x"], **ALLOW)
