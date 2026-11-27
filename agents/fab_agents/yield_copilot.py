"""Yield-copilot: yield-loss attribution that always reports uncertainty.

  attribute -> qualify -> explain
Each item keeps its bootstrap 95% CI. `significant` means the CI lower bound is above zero; items
whose interval spans zero are reported as indistinguishable from noise, never as causes.
Outcomes: attributed | no_significant_loss | no_data | tool_error.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from mcp_fab.tools import Authorizer, FabServices

from fab_agents.common import TOOL_ERRORS, Llm, call_tool, explain, policy

AGENT = "yield_copilot"
Outcome = Literal["attributed", "no_significant_loss", "no_data", "tool_error"]


class YieldState(TypedDict, total=False):
    table: str
    yield_col: str
    factors: list[str]
    top: int
    evidence: list[dict[str, Any]]
    items: list[dict[str, Any]]
    outcome: Outcome | None
    narrative: str
    narrative_source: str
    rejected_reason: str | None
    error: str


def _template(s: YieldState) -> str:
    ev = s["evidence"][0]["id"] if s.get("evidence") else "E1"
    sig = [i for i in s.get("items", []) if i["significant"]]
    if s["outcome"] == "no_data":
        return "Not enough wafers per level to attribute yield loss."
    if s["outcome"] == "no_significant_loss":
        return (
            f"No factor level shows a loss whose 95% interval excludes zero [{ev}]; "
            "the observed differences are not distinguishable from noise."
        )
    parts = [
        f"{i['factor']} = {i['level']} [{ev}]: {i['loss_pts']:.2f} yield points lost "
        f"(95% CI {i['ci_low']:.2f} to {i['ci_high']:.2f}), n = {i['n']}."
        for i in sig[: s["top"]]
    ]
    return " ".join(parts) + " Attribution is correlational; confirm before acting."


def build_yield_copilot(
    svc: FabServices, llm: Llm | None = None, authorize: Authorizer = policy, agent: str = AGENT
) -> Any:
    def attribute(s: YieldState) -> YieldState:
        try:
            ev = call_tool(
                svc, agent, "yield_attribution",
                {"table": s["table"], "yield_col": s["yield_col"], "factors": s["factors"]},
                authorize, s.get("evidence", []),
            )  # fmt: skip
        except TOOL_ERRORS as e:
            return {"outcome": "tool_error", "error": f"yield_attribution: {e}"}
        return {"evidence": [ev], "items": ev["result"]["items"]}

    def qualify(s: YieldState) -> YieldState:
        items = [{**i, "significant": i["ci_low"] > 0} for i in s["items"]]
        if not items:
            return {"items": items, "outcome": "no_data"}
        return {
            "items": items,
            "outcome": "attributed"
            if any(i["significant"] for i in items)
            else "no_significant_loss",
        }

    def explain_node(s: YieldState) -> YieldState:
        tmpl = _template(s)
        if s["outcome"] == "no_data":
            return {"narrative": tmpl, "narrative_source": "template", "rejected_reason": None}
        text, src, why = explain(
            llm,
            "Summarise this yield-loss attribution. Report each confidence interval and say "
            "which items are not distinguishable from noise.",
            s["evidence"],
            tmpl,
        )
        return {"narrative": text, "narrative_source": src, "rejected_reason": why}

    g = StateGraph(YieldState)
    g.add_node("attribute", attribute)
    g.add_node("qualify", qualify)
    g.add_node("explain", explain_node)
    g.add_edge(START, "attribute")
    g.add_conditional_edges(
        "attribute",
        lambda s: "end" if s.get("outcome") == "tool_error" else "next",
        {"end": END, "next": "qualify"},
    )
    g.add_edge("qualify", "explain")
    g.add_edge("explain", END)
    return g.compile()


def run_yield_copilot(
    svc: FabServices,
    table: str,
    yield_col: str,
    factors: list[str],
    llm: Llm | None = None,
    top: int = 3,
    authorize: Authorizer = policy,
    on_event: Callable[[dict], None] | None = None,
) -> YieldState:
    graph = build_yield_copilot(svc, llm, authorize)
    init: YieldState = {
        "table": table, "yield_col": yield_col, "factors": factors, "top": top,
        "evidence": [], "outcome": None,
    }  # fmt: skip
    final: YieldState = init
    for ev in graph.stream(init, stream_mode="values"):
        final = ev
        if on_event:
            on_event(ev)
    return final
