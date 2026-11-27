"""Fab-analyst: ranked root-cause hypotheses for an excursion. Read-only; never confirms.

  spc (optional) -> rank -> assess -> explain
Outcomes: hypotheses_ready | inconclusive (none significant) | no_flags | tool_error.
The record it returns is an `ExcursionRecord` in status `hypotheses_ready`; `excursion.confirm`
(a named human) is the only way it becomes `confirmed`, and nothing here calls it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal, TypedDict
from uuid import UUID

from fab_analytics import excursion
from langgraph.graph import END, START, StateGraph
from mcp_fab.tools import Authorizer, FabServices

from fab_agents.common import TOOL_ERRORS, Llm, call_tool, explain, policy

AGENT = "fab_analyst"
Outcome = Literal["hypotheses_ready", "inconclusive", "no_flags", "tool_error"]


class AnalystState(TypedDict, total=False):
    table: str
    flag_col: str
    factors: list[str]
    fab_id: str
    detected_at: str
    spc_values: list[float] | None
    baseline_n: int
    alpha: float
    evidence: list[dict[str, Any]]
    hypotheses: list[dict[str, Any]]
    outcome: Outcome | None
    record: dict[str, Any] | None
    narrative: str
    narrative_source: str
    rejected_reason: str | None
    error: str


def _template(s: AnalystState) -> str:
    ev = s.get("evidence", [])
    parts: list[str] = []
    spc_ev = next((e for e in ev if e["tool"] == "spc_evaluate"), None)
    if spc_ev:
        hits = spc_ev["result"]["hits"]
        parts.append(
            f"SPC [{spc_ev['id']}]: {len(hits)} rule hit(s)"
            + (f", first at index {hits[0]['index']} ({hits[0]['rule']})." if hits else ".")
        )
    rank_ev = next((e for e in ev if e["tool"] == "rank_root_causes"), None)
    outcome = s.get("outcome")
    if outcome == "no_flags" or rank_ev is None:
        parts.append("No factor level is over-represented among flagged wafers.")
    else:
        h = rank_ev["result"]["hypotheses"][0]
        parts.append(
            f"Top hypothesis [{rank_ev['id']}]: {h['factor']} = {h['level']}, "
            f"{h['flagged_in_level']}/{h['n_level']} flagged "
            f"({h['flag_rate_level']:.1%} vs {h['flag_rate_rest']:.1%} elsewhere), "
            f"adjusted p = {h['p_adjusted']:.3g}."
        )
        if outcome == "inconclusive":
            parts.append(f"Not significant at alpha = {s['alpha']}; treat as a lead, not a cause.")
    parts.append("Proposed only: an engineer must confirm before any root cause is recorded.")
    return " ".join(parts)


def build_fab_analyst(
    svc: FabServices, llm: Llm | None = None, authorize: Authorizer = policy, agent: str = AGENT
) -> Any:
    def spc_node(s: AnalystState) -> AnalystState:
        if not s.get("spc_values"):
            return {}
        try:
            ev = call_tool(
                svc, agent, "spc_evaluate",
                {"values": s["spc_values"], "baseline_n": s["baseline_n"],
                 "rules": ["WE1", "WE2", "WE4"]},
                authorize, s.get("evidence", []),
            )  # fmt: skip
        except TOOL_ERRORS as e:
            return {"outcome": "tool_error", "error": f"spc_evaluate: {e}"}
        return {"evidence": [*s.get("evidence", []), ev]}

    def rank_node(s: AnalystState) -> AnalystState:
        try:
            ev = call_tool(
                svc, agent, "rank_root_causes",
                {"table": s["table"], "flag_col": s["flag_col"], "factors": s["factors"]},
                authorize, s.get("evidence", []),
            )  # fmt: skip
        except TOOL_ERRORS as e:
            return {"outcome": "tool_error", "error": f"rank_root_causes: {e}"}
        return {
            "evidence": [*s.get("evidence", []), ev],
            "hypotheses": ev["result"]["hypotheses"],
        }

    def assess_node(s: AnalystState) -> AnalystState:
        hyps = s["hypotheses"]
        if not hyps:
            return {"outcome": "no_flags"}
        outcome: Outcome = (
            "hypotheses_ready" if hyps[0]["p_adjusted"] < s["alpha"] else "inconclusive"
        )
        rec = excursion.attach_hypotheses(
            excursion.open_excursion(UUID(s["fab_id"]), datetime.fromisoformat(s["detected_at"])),
            [excursion.Hypothesis(**h) for h in hyps],
        )
        return {"outcome": outcome, "record": rec.model_dump(mode="json")}

    def explain_node(s: AnalystState) -> AnalystState:
        tmpl = _template(s)
        if s["outcome"] == "no_flags":
            return {"narrative": tmpl, "narrative_source": "template", "rejected_reason": None}
        text, src, why = explain(
            llm,
            "Summarise these excursion root-cause hypotheses for a process engineer. State that "
            "they are proposals, not confirmed causes.",
            s["evidence"],
            tmpl,
        )
        return {"narrative": text, "narrative_source": src, "rejected_reason": why}

    def route(s: AnalystState) -> str:
        return "end" if s.get("outcome") == "tool_error" else "next"

    g = StateGraph(AnalystState)
    g.add_node("spc", spc_node)
    g.add_node("rank", rank_node)
    g.add_node("assess", assess_node)
    g.add_node("explain", explain_node)
    g.add_edge(START, "spc")
    g.add_conditional_edges("spc", route, {"end": END, "next": "rank"})
    g.add_conditional_edges("rank", route, {"end": END, "next": "assess"})
    g.add_edge("assess", "explain")
    g.add_edge("explain", END)
    return g.compile()


def run_fab_analyst(
    svc: FabServices,
    table: str,
    flag_col: str,
    factors: list[str],
    fab_id: UUID,
    detected_at: datetime,
    llm: Llm | None = None,
    spc_values: list[float] | None = None,
    baseline_n: int = 50,
    alpha: float = 0.05,
    authorize: Authorizer = policy,
    on_event: Callable[[dict], None] | None = None,
) -> AnalystState:
    graph = build_fab_analyst(svc, llm, authorize)
    init: AnalystState = {
        "table": table, "flag_col": flag_col, "factors": factors, "fab_id": str(fab_id),
        "detected_at": detected_at.isoformat(), "spc_values": spc_values,
        "baseline_n": baseline_n, "alpha": alpha, "evidence": [], "outcome": None,
    }  # fmt: skip
    final: AnalystState = init
    for ev in graph.stream(init, stream_mode="values"):
        final = ev
        if on_event:
            on_event(ev)
    return final
