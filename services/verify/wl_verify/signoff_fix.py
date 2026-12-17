"""Signoff-fixer loop (LangGraph): place_route, read violations, propose a config patch, repeat.

Blueprint section 9: inputs are DRC/LVS/STA violations, output is a patched config, guardrail is "max N iterations, then 
escalate to a human". The loop never touches tools directly (every flow run goes through the MCP dispatch layer and its 
`authorize` hook), and a proposer can only change what `knobs.validate_proposal` allows.

Closure is measured by the tools, never claimed: after each run the DRC (Magic + KLayout) and LVS counts come from 
LibreLane's metrics. The best configuration so far is kept, every proposal is applied on top of it (a regression is simply
discarded), and a clean result must also pass a confirming run with the flow's own signoff checkers enabled.

Outcomes:
  clean       no DRC/LVS violations on the first run (and the confirming run passed)
  closed      violations were present and are now zero (confirmed)
  escalated   not closed; `reason` is one of exhausted, no_proposal, no_progress, bad_proposal,
              unconfirmed
  tool_error  infrastructure error or no measurable result; retrying the design will not help
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from mcp_eda.tools import Authorizer, deny_all, dispatch

from adapters.contract import FlowBackend, StageResult
from adapters.manifest import config_hash
from wl_verify.knobs import validate_proposal

Outcome = Literal["clean", "closed", "escalated", "tool_error"]
CLOSURE_KEYS = ("drc_count", "klayout_drc_count", "lvs_error_count")
_RULE_OK = re.compile(r"^[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)?$")


def signoff_total(metrics: dict[str, float]) -> int | None:
    """DRC (Magic + KLayout) plus LVS violation count; None when the tools reported none of them."""
    present = [metrics[k] for k in CLOSURE_KEYS if k in metrics]
    return int(sum(present)) if present else None


def summarize(res: StageResult) -> dict[str, Any]:
    """Structured, untrusted-text-free view of a flow result: counts and sanitized rule ids only."""
    m = res.metrics
    rules: dict[str, int] = {}
    for v in res.violations:
        if v.get("kind") == "drc" and v.get("bbox") is not None:
            rule = v.get("rule", "UNKNOWN")
            rule = rule if _RULE_OK.match(rule) else "UNKNOWN"
            rules[rule] = rules.get(rule, 0) + 1
    lvs = {
        k.removeprefix("lvs_"): int(m[k])
        for k in (
            "lvs_unmatched_device",
            "lvs_unmatched_net",
            "lvs_unmatched_pin",
            "lvs_net_difference",
            "lvs_device_difference",
            "lvs_property_fail",
        )
        if m.get(k, 0) > 0
    }
    return {
        "total": signoff_total(m),
        "drc": int(m.get("drc_count", 0)),
        "klayout_drc": int(m.get("klayout_drc_count", 0)),
        "lvs": int(m.get("lvs_error_count", 0)),
        "drc_rules": dict(sorted(rules.items(), key=lambda kv: -kv[1])[:10]),
        "lvs_classes": lvs,
        "antenna": int(m.get("antenna_nets", 0) + m.get("route_antenna_count", 0)),
        "wns_ns": m.get("wns_ns"),
        "hold_ws_ns": m.get("hold_ws_ns"),
        "max_slew": int(m.get("max_slew_count", 0)),
        "max_cap": int(m.get("max_cap_count", 0)),
    }


class Proposal:
    def __init__(
        self,
        base: dict[str, Any] | None = None,
        overrides: dict[str, Any] | None = None,
        note: str = "",
    ) -> None:
        self.base = base or {}
        self.overrides = overrides or {}
        self.note = note


class Proposer(Protocol):
    def propose(
        self, summary: dict[str, Any], cfg: dict[str, Any], history: list[dict[str, Any]]
    ) -> Proposal | None:
        """Return a change on top of `cfg` (best configuration so far), or None if out of ideas."""
        ...


# LVS class (see `summarize`) -> overrides per playbook rung, on top of the shared routing ladder. Only knobs the allowlist 
# accepts. Net mismatches (shorts/opens) follow congested routing, so they get a stronger global-route margin and more 
# detailed-route effort; device and pin mismatches are well/tap-connectivity symptoms, so they tighten tap spacing. 
# `property_fail` is a device-sizing mismatch with no config-level fix: it gets nothing extra and ends in 
# escalation. These are heuristics, not measured closure rates (nothing has run against the real tool image yet).
_NET_RUNGS: tuple[dict[str, Any], ...] = (
    {"GRT_ADJUSTMENT": 0.2, "DRT_OPT_ITERS": 64},
    {"GRT_ADJUSTMENT": 0.3, "GRT_OVERFLOW_ITERS": 100},
    {"GRT_ADJUSTMENT": 0.4, "GRT_OVERFLOW_ITERS": 150, "DRT_OPT_ITERS": 128},
)
_TAP_RUNGS: tuple[dict[str, Any], ...] = (
    {"FP_TAPCELL_DIST": 12},
    {"FP_TAPCELL_DIST": 9},
    {"FP_TAPCELL_DIST": 6},
)
LVS_RUNGS: dict[str, tuple[dict[str, Any], ...]] = {
    "unmatched_net": _NET_RUNGS,
    "net_difference": _NET_RUNGS,
    "unmatched_device": _TAP_RUNGS,
    "device_difference": _TAP_RUNGS,
    "unmatched_pin": _TAP_RUNGS,
}


def _ladder(summary: dict[str, Any], cfg: dict[str, Any], k: int) -> Proposal | None:
    """Deterministic playbook: rung `k` for every violation class present (the no-LLM baseline)."""
    util, dens = cfg.get("core_util", 40), cfg.get("target_density_pct", 50)
    base: dict[str, Any] = {}
    over: dict[str, Any] = {}
    routing = summary["drc"] + summary["klayout_drc"] + summary["lvs"] > 0
    if routing:  # LVS shorts/opens usually follow DRC-violating routing, so they share the ladder
        rungs = [
            ({"core_util": util - 10, "target_density_pct": dens - 10}, {"DRT_OPT_ITERS": 64}),
            (
                {"core_util": util - 10, "target_density_pct": dens - 5},
                {"PL_ROUTABILITY_DRIVEN": True, "GRT_ADJUSTMENT": 0.15},
            ),
            (
                {"core_util": util - 5},
                {"GRT_OVERFLOW_ITERS": 100, "DRT_OPT_ITERS": 128, "FP_ASPECT_RATIO": 1.0},
            ),
        ]
        if k < len(rungs):
            base |= rungs[k][0]
            over |= rungs[k][1]
    for cls in summary["lvs_classes"]:
        lvs_rungs = LVS_RUNGS.get(cls, ())
        if k < len(lvs_rungs):
            over |= lvs_rungs[k]
    if summary["antenna"] > 0:
        rungs_a = [
            {
                "RUN_ANTENNA_REPAIR": True,
                "GRT_ANTENNA_REPAIR_ITERS": 5,
                "GRT_ANTENNA_REPAIR_MARGIN": 10,
                "DIODE_ON_PORTS": "in",
            },
            {"RUN_HEURISTIC_DIODE_INSERTION": True, "DRT_ANTENNA_REPAIR_ITERS": 5},
        ]
        if k < len(rungs_a):
            over |= rungs_a[k]
    if (summary["wns_ns"] or 0) < 0:
        margin = (0.1, 0.3, 0.5)[min(k, 2)]
        over |= {
            "PL_TIMING_DRIVEN": True,
            "PL_RESIZER_SETUP_SLACK_MARGIN": margin,
            "GRT_RESIZER_SETUP_SLACK_MARGIN": margin,
        }
    if (summary["hold_ws_ns"] or 0) < 0:
        margin = (0.1, 0.3, 0.5)[min(k, 2)]
        over |= {"PL_RESIZER_HOLD_SLACK_MARGIN": margin, "GRT_RESIZER_HOLD_SLACK_MARGIN": margin}
    if summary["max_slew"] or summary["max_cap"]:
        pct = (30, 50, 70)[min(k, 2)]
        over |= {"DESIGN_REPAIR_MAX_SLEW_PCT": pct, "DESIGN_REPAIR_MAX_CAP_PCT": pct}
    base = {
        key: max(lo, val)
        for key, val in base.items()
        for lo in ((20 if key == "core_util" else 25),)
    }
    return Proposal(base, over, f"playbook rung {k + 1}") if (base or over) else None


class PlaybookProposer:
    def propose(
        self, summary: dict[str, Any], cfg: dict[str, Any], history: list[dict[str, Any]]
    ) -> Proposal | None:
        return _ladder(summary, cfg, len(history) - 1)


class FixState(TypedDict, total=False):
    netlist: str
    cfg: dict[str, Any]  # best configuration so far (PnrCfg fields; `overrides` is a nested dict)
    candidate: dict[str, Any]  # configuration to run next
    delta: dict[str, Any]  # what the proposer changed relative to the best configuration
    best_total: int | None
    best_summary: dict[str, Any]
    initial_total: int | None
    attempt: int
    max_iters: int
    seen: list[str]
    history: list[dict[str, Any]]
    last: dict[str, Any]
    outcome: Outcome | None
    reason: str


def _merge(cfg: dict[str, Any], base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    return {**cfg, **base, "overrides": {**cfg.get("overrides", {}), **over}}


def _key(cfg: dict[str, Any]) -> str:
    return config_hash({k: v for k, v in cfg.items() if k != "report_only"})


def _score(total: int, summary: dict[str, Any]) -> tuple[int, float]:
    return total, -(summary["wns_ns"] or 0.0)  # fewer violations first, then less negative slack


def build_graph(
    backend: FlowBackend,
    proposer: Proposer,
    agent: str = "signoff_fixer",
    authorize: Authorizer = deny_all,
    confirm: bool = True,
) -> Any:
    def run(state: FixState) -> FixState:
        n = state.get("attempt", 0) + 1
        cand = state["candidate"]
        res = dispatch(
            backend, agent, "place_route",
            {"netlist": state["netlist"], "cfg": {**cand, "report_only": True}},
            authorize=authorize,
        )  # fmt: skip
        summary = summarize(res)
        total = summary["total"]
        entry: dict[str, Any] = {
            "attempt": n,
            "status": res.status,
            "total": total,
            "summary": summary,
            "cfg_delta": state.get("delta", {}),
            "accepted": False,
        }
        out: FixState = {
            "attempt": n,
            "last": res.model_dump(),
            "seen": [*state.get("seen", []), _key(cand)],
        }
        # A candidate the flow rejects before it can report counts (e.g. an infeasible floorplan) is a bad candidate, 
        # not an infrastructure failure: discard it and keep the best so far. The first run has nothing to fall back on, 
        # and "error" is infrastructure, so both still stop.
        if res.status == "error" or (total is None and n == 1):
            out["history"] = [*state.get("history", []), entry]
            out["outcome"], out["reason"] = "tool_error", "no measurable result"
            return out
        best = state.get("best_total")
        if total is not None and (
            best is None or _score(total, summary) < _score(best, state["best_summary"])
        ):
            entry["accepted"] = True
            out |= {"cfg": cand, "best_total": total, "best_summary": summary}
        if n == 1:
            out["initial_total"] = total
        out["history"] = [*state.get("history", []), entry]
        return out

    def after_run(state: FixState) -> str:
        if state.get("outcome"):
            return "done"
        if state.get("best_total") == 0:
            return "confirm"
        if state["attempt"] >= state["max_iters"]:
            return "escalate_exhausted"
        return "propose"

    def propose(state: FixState) -> FixState:
        p = proposer.propose(state["best_summary"], dict(state["cfg"]), list(state["history"]))
        if p is None:
            return {"outcome": "escalated", "reason": "no_proposal"}
        ok_base, ok_over, rejected = validate_proposal(p.base, p.overrides)
        if rejected:
            hist = list(state["history"])
            hist[-1] = {**hist[-1], "rejected": rejected}
            if not ok_base and not ok_over:
                return {"history": hist, "outcome": "escalated", "reason": "bad_proposal"}
            state = {**state, "history": hist}
        cand = _merge(state["cfg"], ok_base, ok_over)
        if _key(cand) in state["seen"]:
            return {"outcome": "escalated", "reason": "no_progress"}
        return {
            "candidate": cand,
            "delta": {**ok_base, **ok_over},
            "history": state["history"],
        }

    def after_propose(state: FixState) -> str:
        return "done" if state.get("outcome") else "run"

    def confirm_node(state: FixState) -> FixState:
        if not confirm:
            first = state["initial_total"] == 0
            return {"outcome": "clean" if first else "closed"}
        res = dispatch(
            backend, agent, "place_route",
            {"netlist": state["netlist"], "cfg": {**state["cfg"], "report_only": False}},
            authorize=authorize,
        )  # fmt: skip
        hist = [*state["history"], {"confirm": res.status, "total": signoff_total(res.metrics)}]
        if res.status == "ok":
            return {
                "history": hist,
                "outcome": "clean" if state["initial_total"] == 0 else "closed",
            }
        if res.status == "error":
            return {"history": hist, "outcome": "tool_error", "reason": "confirm run errored"}
        return {"history": hist, "outcome": "escalated", "reason": "unconfirmed"}

    g = StateGraph(FixState)
    g.add_node("run", run)
    g.add_node("propose", propose)
    g.add_node("confirm", confirm_node)
    g.add_node("escalate_exhausted", lambda s: {"outcome": "escalated", "reason": "exhausted"})
    g.add_node("done", lambda s: {})
    g.add_edge(START, "run")
    g.add_conditional_edges(
        "run",
        after_run,
        {
            "done": "done",
            "confirm": "confirm",
            "escalate_exhausted": "escalate_exhausted",
            "propose": "propose",
        },
    )
    g.add_conditional_edges("propose", after_propose, {"done": "done", "run": "run"})
    g.add_edge("confirm", "done")
    g.add_edge("escalate_exhausted", "done")
    g.add_edge("done", END)
    return g.compile()


def run_signoff_fix(
    backend: FlowBackend,
    proposer: Proposer,
    netlist: str,
    cfg: dict[str, Any],
    max_iters: int = 4,
    agent: str = "signoff_fixer",
    authorize: Authorizer = deny_all,
    confirm: bool = True,
    on_event: Callable[[dict], None] | None = None,
) -> dict[str, Any]:
    """Run the loop. `max_iters` counts flow runs including the first (unmodified) one."""
    graph = build_graph(backend, proposer, agent, authorize, confirm)
    start = {**cfg, "overrides": dict(cfg.get("overrides", {}))}
    init: FixState = {
        "netlist": netlist,
        "cfg": start,
        "candidate": dict(start),
        "attempt": 0,
        "max_iters": max_iters,
        "seen": [],
        "history": [],
        "outcome": None,
    }
    final: FixState = init
    for ev in graph.stream(init, stream_mode="values"):
        final = ev
        if on_event:
            on_event(ev)
    initial = final.get("initial_total")
    best = final.get("best_total")
    outcome = final.get("outcome")
    closed = max(0, initial - best) if initial is not None and best is not None else 0
    # A report-only run that read zero is a claim until the confirming run (flow's own checkers on) agrees. If it did  
    # not, or errored, nothing was closed: counting it would inflate the rate.
    if best == 0 and outcome not in ("clean", "closed"):
        closed = 0
    return {
        "outcome": outcome,
        "confirmed": outcome in ("clean", "closed"),
        "reason": final.get("reason", ""),
        "initial_total": initial,
        "best_total": best,
        "closed": closed,
        "closure_rate": (closed / initial) if initial else None,
        "attempts": final.get("attempt", 0),
        "best_cfg": final.get("cfg"),
        "history": final.get("history", []),
    }
