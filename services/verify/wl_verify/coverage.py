"""Coverage-closure loop (LangGraph): simulate, read coverage holes, extend the testbench, repeat.

Testbench agent (blueprint section 9): coverage and mutation thresholds are its guardrail. Here the
guardrails are:
  - coverage is credited only from a run that *passed* (exit 0 and the pass marker); a failing
    candidate is discarded and the best passing testbench is kept, so coverage never goes down;
  - a failing *seed* testbench is never "fixed" by the loop: that is a design/test mismatch for a
    human or the RTL agent (`seed_failed`), otherwise a bug could be tested away;
  - the testbench writer sees only structured holes, and its output is validated before use.

Not covered yet (blueprint also names it): a mutation score. Coverage shows what ran, not that the
checks would catch a bug; keep that in mind before reading `met` as "verified".

Outcomes:
  met          best coverage reached the target
  exhausted    max_attempts used, target not reached
  no_progress  no new coverage for `patience` candidates, or the writer returned a repeat
  seed_failed  the starting testbench did not pass
  bad_patch    the writer returned an unacceptable testbench
  tool_error   infrastructure error or no coverage data
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from mcp_eda.tools import Authorizer, deny_all, dispatch

from adapters.contract import FlowBackend
from adapters.open.verify import PASS_MARKER

Outcome = Literal["met", "exhausted", "no_progress", "seed_failed", "bad_patch", "tool_error"]
MAX_TB_BYTES = 256 * 1024
_FORBIDDEN = re.compile(r"\$system|import\s+\"DPI|\bimport\s+\"DPI-C", re.I)
EPS = 1e-9


class TbWriter(Protocol):
    def write(
        self,
        tb: str,
        sources: dict[str, str],
        top: str,
        tb_top: str,
        holes: list[dict[str, Any]],
        note: str,
    ) -> str | None: ...


def validate_tb(tb: str | None, tb_top: str) -> str | None:
    if not tb or not tb.strip():
        return "empty testbench"
    if len(tb.encode()) > MAX_TB_BYTES:
        return "testbench too large"
    if PASS_MARKER not in tb:
        return f"testbench never prints {PASS_MARKER}"
    if not re.search(rf"\bmodule\s+{re.escape(tb_top)}\b", tb):
        return f"testbench has no module {tb_top}"
    if _FORBIDDEN.search(tb):
        return "testbench uses a forbidden construct"
    return None


class CovState(TypedDict, total=False):
    sources: dict[str, str]
    top: str
    tb_top: str
    tb: str  # candidate to run
    best_tb: str
    best_cov: float | None
    baseline_cov: float | None
    holes: list[dict[str, Any]]
    target: float
    attempt: int
    max_attempts: int
    patience: int
    stagnant: int
    note: str
    seen: list[str]
    history: list[dict[str, Any]]
    outcome: Outcome | None


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def build_graph(
    backend: FlowBackend,
    writer: TbWriter,
    work_dir: Path,
    agent: str = "testbench",
    authorize: Authorizer = deny_all,
) -> Any:
    def sim(state: CovState) -> CovState:
        n = state.get("attempt", 0) + 1
        d = work_dir / f"attempt_{n:02d}"
        d.mkdir(parents=True, exist_ok=True)
        paths = []
        for name, text in state["sources"].items():
            (d / Path(name).name).write_text(text)
            paths.append(str(d / Path(name).name))
        tb_path = d / "tb.sv"
        tb_path.write_text(state["tb"])
        sim_cfg = {"top": state["top"], "tb_top": state["tb_top"]}
        res = dispatch(
            backend, agent, "simulate",
            {"rtl": paths, "tb": str(tb_path), "cfg": sim_cfg},
            authorize=authorize,
        )  # fmt: skip
        cov = res.metrics.get("coverage_pct")
        entry: dict[str, Any] = {
            "attempt": n,
            "status": res.status,
            "coverage_pct": cov,
            "accepted": False,
        }
        out: CovState = {"attempt": n, "seen": [*state.get("seen", []), _digest(state["tb"])]}
        hist = [*state.get("history", []), entry]
        out["history"] = hist
        if res.status == "error":
            out["outcome"] = "tool_error"
            return out
        if res.status == "fail":
            if n == 1:
                out["outcome"] = "seed_failed"
                entry["errors"] = [v.get("message", "") for v in res.violations[:5]]
            else:  # discard the candidate, remember why, keep the best passing testbench
                msgs = [v.get("message", "") for v in res.violations if v["severity"] == "error"]
                out["note"] = "; ".join(msgs[:3])[:300]
                out["stagnant"] = state.get("stagnant", 0) + 1
            return out
        if cov is None:
            out["outcome"] = "tool_error"
            entry["errors"] = ["passing run produced no coverage data"]
            return out
        best = state.get("best_cov")
        if best is None or cov > best + EPS:
            entry["accepted"] = True
            out |= {
                "best_cov": cov,
                "best_tb": state["tb"],
                "holes": [v for v in res.violations if v.get("kind") == "coverage_hole"],
                "stagnant": 0,
                "note": "",
            }
            if n == 1:
                out["baseline_cov"] = cov
        else:
            out["stagnant"] = state.get("stagnant", 0) + 1
            out["note"] = "no new coverage"
        if out.get("best_cov", best) is not None and out.get("best_cov", best) >= state["target"]:
            out["outcome"] = "met"
        return out

    def after_sim(state: CovState) -> str:
        if state.get("outcome"):
            return "done"
        if state["attempt"] >= state["max_attempts"]:
            return "exhausted"
        if state.get("stagnant", 0) >= state["patience"]:
            return "stalled"
        return "propose"

    def propose(state: CovState) -> CovState:
        new = writer.write(
            state["best_tb"], dict(state["sources"]), state["top"], state["tb_top"],
            list(state.get("holes", [])), state.get("note", ""),
        )  # fmt: skip
        if (why := validate_tb(new, state["tb_top"])) is not None:
            return {
                "outcome": "bad_patch",
                "history": [*state["history"], {"patch_rejected": why}],
            }
        assert new is not None
        if _digest(new) in state["seen"]:
            return {"outcome": "no_progress"}
        return {"tb": new}

    g = StateGraph(CovState)
    g.add_node("sim", sim)
    g.add_node("propose", propose)
    g.add_node("exhausted", lambda s: {"outcome": "exhausted"})
    g.add_node("stalled", lambda s: {"outcome": "no_progress"})
    g.add_node("done", lambda s: {})
    g.add_edge(START, "sim")
    g.add_conditional_edges(
        "sim",
        after_sim,
        {"done": "done", "exhausted": "exhausted", "stalled": "stalled", "propose": "propose"},
    )
    g.add_conditional_edges(
        "propose", lambda s: "done" if s.get("outcome") else "sim", {"done": "done", "sim": "sim"}
    )
    g.add_edge("exhausted", "done")
    g.add_edge("stalled", "done")
    g.add_edge("done", END)
    return g.compile()


def run_coverage_loop(
    backend: FlowBackend,
    writer: TbWriter,
    sources: dict[str, str],
    tb: str,
    top: str,
    work_dir: Path,
    tb_top: str = "tb",
    target_pct: float = 90.0,
    max_attempts: int = 5,
    patience: int = 2,
    agent: str = "testbench",
    authorize: Authorizer = deny_all,
    on_event: Callable[[dict], None] | None = None,
) -> dict[str, Any]:
    graph = build_graph(backend, writer, work_dir, agent, authorize)
    init: CovState = {
        "sources": dict(sources),
        "top": top,
        "tb_top": tb_top,
        "tb": tb,
        "best_tb": tb,
        "target": target_pct,
        "attempt": 0,
        "max_attempts": max_attempts,
        "patience": patience,
        "stagnant": 0,
        "seen": [],
        "history": [],
        "holes": [],
        "outcome": None,
    }
    final: CovState = init
    for ev in graph.stream(init, stream_mode="values"):
        final = ev
        if on_event:
            on_event(ev)
    base, best = final.get("baseline_cov"), final.get("best_cov")
    return {
        "outcome": final.get("outcome"),
        "baseline_cov": base,
        "final_cov": best,
        "gain": (best - base) if base is not None and best is not None else None,
        "attempts": final.get("attempt", 0),
        "best_tb": final.get("best_tb", tb),
        "history": final.get("history", []),
    }
