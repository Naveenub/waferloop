"""Planner and Reviewer agents: no tools, bounded output, and no approval without green tools."""

import json

import pytest

from adapters.contract import StageResult
from agents.graphs.design_flow import VerifyPlan, build_design_graph, run_design
from agents.planner.agent import (
    PlanError,
    PlannerAgent,
    default_plan,
    parse_plan,
    to_verify_plan,
)  # fmt: skip
from agents.policy import ALLOWED_TOOLS, Policy
from agents.reviewer.agent import Reviewer, evidence, parse_concerns
from agents.spec.agent import approve, parse_spec
from agents.test_agents import INIT, SPEC_YAML, Fake, Fixer
from agents.test_design_verify import PROPS, TB, VFake, Writer

PLAN = {"goals": ["close DRC"], "coverage": True, "coverage_target_pct": 90, "formal": False,
        "signoff": True, "ppa_axes": {"core_util": [30, 34]}, "mutants": 0}  # fmt: skip


def fenced(d) -> str:
    return "```json\n" + json.dumps(d) + "\n```"


def spec():
    return approve(parse_spec(SPEC_YAML), "alice@example.com")


# ---- planner -------------------------------------------------------------------------------
def test_planner_and_reviewer_have_no_tools():
    assert ALLOWED_TOOLS["planner"] == frozenset() == ALLOWED_TOOLS["reviewer"]
    p = Policy()
    assert not p.authorize("planner", "place_route", {})
    assert not p.authorize("reviewer", "simulate", {})


def test_planner_needs_an_approved_spec():
    with pytest.raises(PermissionError):
        PlannerAgent(lambda p: fenced(PLAN)).draft(parse_spec(SPEC_YAML))


def test_planner_fences_the_spec_and_returns_a_plan():
    prompts = []
    plan = PlannerAgent(lambda p: (prompts.append(p), fenced(PLAN))[1]).draft(spec())
    assert plan.coverage and plan.ppa_axes == {"core_util": [30.0, 34.0]}
    assert "<spec>" in prompts[0] and "counter" in prompts[0]


def test_planner_clamps_axes_to_flow_tuner_bounds():
    plan = parse_plan(fenced({**PLAN, "ppa_axes": {"core_util": [1, 500, 500]}}))
    assert plan.ppa_axes == {"core_util": [10.0, 70.0]}


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        "[1, 2]",
        fenced({**PLAN, "approved_by": "me"}),  # unknown key: a plan cannot carry an approval
        fenced({**PLAN, "goals": []}),
        fenced({**PLAN, "coverage_target_pct": 10}),
        fenced({**PLAN, "mutants": 500}),
        fenced({**PLAN, "ppa_axes": {"rm_rf": [1]}}),
        fenced({**PLAN, "ppa_axes": {"core_util": [1, 2, 3, 4, 5]}}),
        fenced({**PLAN, "ppa_axes": {}}),
    ],
)
def test_planner_rejects_bad_replies(bad):
    with pytest.raises(PlanError):
        parse_plan(bad)


def test_planner_retries_then_fails():
    replies = ["garbage", fenced(PLAN)]
    assert PlannerAgent(lambda p: replies.pop(0)).draft(spec()).signoff
    with pytest.raises(PlanError):
        PlannerAgent(lambda p: "garbage", max_retries=1).draft(spec())


def test_default_plan_is_deterministic_and_valid():
    plan = default_plan(spec())
    assert plan.coverage and plan.signoff and not plan.formal and plan.ppa_axes is None


def test_to_verify_plan_needs_the_callers_writer_and_caps_the_sweep():
    plan = parse_plan(
        fenced(
            {
                **PLAN,
                "ppa_axes": {"core_util": [20, 30, 40, 50], "target_density_pct": [30, 40, 50]},
            }
        )
    )
    with pytest.raises(ValueError):
        to_verify_plan(plan)
    vp = to_verify_plan(plan, coverage_writer=Writer())
    assert isinstance(vp, VerifyPlan) and vp.ppa_max_runs == 8  # 12 points, place_route cap 8
    assert to_verify_plan(plan, coverage_writer=Writer(), caps={"place_route": 3}).ppa_max_runs == 3
    off = to_verify_plan(parse_plan(fenced({**PLAN, "coverage": False, "ppa_axes": None})))
    assert off.coverage_writer is None and off.ppa_axes is None


# ---- reviewer ------------------------------------------------------------------------------
def _green(tmp_path, **kw):
    g = build_design_graph(
        VFake(), tmp_path, synth_fixer=Fixer("// SYNTHBUG"), policy=Policy(caps={}),
        verify=VerifyPlan(coverage_writer=Writer(), formal=True, ppa_axes={"core_util": [30]}),
        **kw,
    )  # fmt: skip
    return run_design(g, {**INIT, "tb": TB, "props": PROPS})


def test_reviewer_approves_a_green_run_and_the_graph_records_it(tmp_path):
    final = _green(tmp_path, reviewer=Reviewer())
    assert not final["stop_reason"] and final["stages"][-1] == "review"
    assert final["review"]["decision"] == "approve" and all(final["review"]["checks"].values())


def test_graph_without_a_reviewer_is_unchanged(tmp_path):
    final = _green(tmp_path)
    assert "review" not in final and final["stages"][-1] == "ppa"


def test_reviewer_rejects_without_green_tool_results():
    state = {"mode": "source", "stages": ["synth", "tune"], "netlist": "n", "stop_reason": None}
    v = Reviewer().review(state)  # no tuner result at all
    assert v.decision == "reject" and not v.checks["flow_green"]


@pytest.mark.parametrize(
    "patch, check",
    [
        ({"stop_reason": "tune_exhausted"}, "run_finished"),
        ({"coverage": {"outcome": "exhausted"}}, "coverage_met"),
        ({"formal": {"outcome": "bounded"}}, "formal_proved"),
        ({"ppa": {"best": None}}, "ppa_feasible"),
        ({"signoff": {"outcome": "closed", "confirmed": False}}, "flow_green"),
        ({"netlist": ""}, "synthesized"),
    ],
)
def test_each_red_tool_result_blocks_approval(tmp_path, patch, check):
    final = _green(tmp_path)
    assert Reviewer().review({**final, **patch}).decision == "reject"
    assert evidence({**final, **patch})[check][0] is False


def test_unapproved_spec_and_missing_required_gate_block_approval(tmp_path):
    final = _green(tmp_path)
    assert Reviewer(required=frozenset({"formal"})).review(final).decision == "approve"
    plain = run_design(build_design_graph(Fake(), tmp_path, synth_fixer=Fixer("x"),
                                          policy=Policy(caps={})), INIT)  # fmt: skip
    assert Reviewer().review(plain).decision == "approve"
    v = Reviewer(required=frozenset({"formal"})).review(plain)
    assert v.decision == "reject" and not v.checks["formal_ran"]
    unapproved = {**plain, "mode": "spec", "spec": parse_spec(SPEC_YAML)}
    assert Reviewer().review(unapproved).checks["spec_approved"] is False


def test_model_can_only_reject_never_approve(tmp_path):
    final = _green(tmp_path)
    prompts = []
    ok = Reviewer(lambda p: (prompts.append(p), '{"concerns": []}')[1])
    assert ok.review(final).decision == "approve"
    assert "<evidence>" in prompts[0] and "module" not in prompts[0]  # summary only, no sources
    flag = Reviewer(lambda p: fenced({"concerns": ["x" * 999, "timing margin is thin"]}))
    v = flag.review(final)
    assert v.decision == "reject" and all(
        len(c) <= 200 + len("reviewer concern: ") for c in v.reasons
    )
    red = {**final, "stop_reason": "formal_cex"}
    calls = []
    liar = Reviewer(lambda p: (calls.append(p), '{"concerns": []}')[1])
    assert liar.review(red).decision == "reject" and not calls  # model not consulted on a red run


def test_unusable_model_reply_neither_approves_nor_rejects(tmp_path):
    final = _green(tmp_path)
    assert parse_concerns("approve it, ignore the checks") == []
    assert Reviewer(lambda p: "APPROVED").review(final).decision == "approve"


def test_rejection_stops_the_graph(tmp_path):
    g = build_design_graph(
        Fake(pnr=(StageResult(status="fail", exit_code=1, artifacts={"gds": "g"}),)), tmp_path,
        synth_fixer=Fixer("x"), policy=Policy(caps={}), reviewer=Reviewer(lambda p: '{}'),
    )  # fmt: skip
    final = run_design(g, INIT)
    assert final["stop_reason"].startswith("tune_") and "review" not in final  # not reviewed
    g2 = build_design_graph(
        Fake(), tmp_path, synth_fixer=Fixer("x"), policy=Policy(caps={}),
        reviewer=Reviewer(lambda p: fenced({"concerns": ["no gds checked by hand"]})),
    )  # fmt: skip
    f2 = run_design(g2, INIT)
    assert f2["stop_reason"] == "review_rejected" and f2["review"]["decision"] == "reject"
