"""RTL fix loop (LangGraph): run a gate stage -> if rejected, ask a Fixer for a patch -> re-run.

The gate is `stage`: "synthesize" (default, the P0 loop), "lint" (RTL agent gate) or "simulate"
(testbench gate; failures go back to the RTL, blueprint section 10 step 3).

The loop never touches tools directly. Every synthesis call goes through the MCP dispatch layer,
so the policy hook (`authorize`) applies to the agent exactly as it does for any other caller.
The Fixer (an LLM in production) sees only structured violations, never raw tool commands, and
its output is validated before it is written to disk.

Terminal states (`outcome`):
  clean         synthesis passed on the first try
  fixed         synthesis passed after >= 1 patch
  exhausted     max_attempts reached, still failing
  no_progress   fixer returned nothing new (no change, or a source set already tried)
  bad_patch     fixer returned an invalid patch (unknown file, empty, oversized)
  tool_error    infrastructure error from the backend; retrying the design will not help
  low_coverage  (testbench agent) the testbench passes but covers less than the required minimum
  weak_mutation (testbench agent) the testbench passes but kills too few RTL mutants
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from mcp_eda.tools import Authorizer, deny_all, dispatch

from adapters.contract import FlowBackend, StageResult

MAX_FILE_BYTES = 1024 * 1024
Outcome = Literal[
    "clean", "fixed", "exhausted", "no_progress", "bad_patch", "tool_error",
    "low_coverage", "weak_mutation",
]  # fmt: skip


class Fixer(Protocol):
    def fix(self, sources: dict[str, str], top: str, violations: list[dict]) -> dict[str, str]:
        """Return full replacement text for each file to change (keys must be existing files)."""
        ...


class FixState(TypedDict, total=False):
    sources: dict[str, str]  # file name -> text
    top: str
    attempt: int  # number of synthesis runs so far
    max_attempts: int
    seen: list[str]  # digests of source sets already synthesized
    last: dict[str, Any]  # last StageResult as dict
    history: list[dict[str, Any]]  # per-attempt summary
    outcome: Outcome | None
    netlist: str
    gates: dict[str, float]  # testbench gate measurements: coverage_pct, mutation_score


def _digest(sources: dict[str, str]) -> str:
    h = hashlib.sha256()
    for k in sorted(sources):
        h.update(k.encode() + b"\0" + sources[k].encode() + b"\0")
    return h.hexdigest()


def validate_patch(sources: dict[str, str], patch: dict[str, str]) -> str | None:
    """Return a reason string if the patch is unacceptable, else None."""
    if not patch:
        return "empty patch"
    for name, text in patch.items():
        if name not in sources:
            return f"patch touches unknown file {name!r}"
        if not text.strip():
            return f"patch empties {name!r}"
        if len(text.encode()) > MAX_FILE_BYTES:
            return f"patch for {name!r} too large"
    return None


def build_graph(
    backend: FlowBackend,
    fixer: Fixer,
    work_dir: Path,
    agent: str = "rtl_fix",
    authorize: Authorizer = deny_all,
    cfg: dict | None = None,
    stage: str = "synthesize",
    tb: str | None = None,
) -> Any:
    cfg = cfg or {}
    if stage not in ("synthesize", "lint", "simulate"):
        raise ValueError(f"unsupported gate stage {stage!r}")
    if stage == "simulate" and not tb:
        raise ValueError("stage 'simulate' needs a testbench path (tb)")

    def synth(state: FixState) -> FixState:
        n = state.get("attempt", 0) + 1
        src_dir = work_dir / f"attempt_{n:02d}"
        src_dir.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        for name, text in state["sources"].items():
            safe = Path(name).name  # never write outside the attempt dir
            (src_dir / safe).write_text(text)
            paths.append(str(src_dir / safe))
        args: dict[str, Any] = (
            {"rtl": paths, "tb": tb, "cfg": cfg}
            if stage == "simulate"
            else {"rtl": paths, "top": state["top"], "cfg": cfg}
        )
        res: StageResult = dispatch(backend, agent, stage, args, authorize=authorize)
        errors = [v for v in res.violations if v.get("severity") == "error"]
        entry = {"attempt": n, "status": res.status, "errors": errors[:20]}
        out: FixState = {
            "attempt": n,
            "last": res.model_dump(),
            "history": [*state.get("history", []), entry],
            "seen": [*state.get("seen", []), _digest(state["sources"])],
        }
        if res.status == "ok":
            out["outcome"] = "clean" if n == 1 else "fixed"
            out["netlist"] = res.artifacts.get("netlist", "")
        elif res.status == "error":
            out["outcome"] = "tool_error"
        elif n >= state["max_attempts"]:
            out["outcome"] = "exhausted"
        return out

    def propose(state: FixState) -> FixState:
        errors = [v for v in state["last"]["violations"] if v.get("severity") == "error"]
        patch = fixer.fix(dict(state["sources"]), state["top"], errors)
        if (reason := validate_patch(state["sources"], patch)) is not None:
            return {
                "outcome": "bad_patch",
                "history": [*state["history"], {"patch_rejected": reason}],
            }
        new = {**state["sources"], **patch}
        if _digest(new) in state["seen"]:
            return {"outcome": "no_progress"}
        return {"sources": new}

    def after_synth(state: FixState) -> str:
        return "done" if state.get("outcome") else "propose"

    def after_propose(state: FixState) -> str:
        return "done" if state.get("outcome") else "synth"

    g = StateGraph(FixState)
    g.add_node("synth", synth)
    g.add_node("propose", propose)
    g.add_node("done", lambda s: {})
    g.add_edge(START, "synth")
    g.add_conditional_edges("synth", after_synth, {"done": "done", "propose": "propose"})
    g.add_conditional_edges("propose", after_propose, {"done": "done", "synth": "synth"})
    g.add_edge("done", END)
    return g.compile()


def run_fix_loop(
    backend: FlowBackend,
    fixer: Fixer,
    sources: dict[str, str],
    top: str,
    work_dir: Path,
    max_attempts: int = 4,
    agent: str = "rtl_fix",
    authorize: Authorizer = deny_all,
    cfg: dict | None = None,
    on_event: Callable[[dict], None] | None = None,
    stage: str = "synthesize",
    tb: str | None = None,
) -> FixState:
    graph = build_graph(backend, fixer, work_dir, agent, authorize, cfg, stage, tb)
    init: FixState = {
        "sources": dict(sources),
        "top": top,
        "attempt": 0,
        "max_attempts": max_attempts,
        "seen": [],
        "history": [],
        "outcome": None,
    }
    final: FixState = init
    for ev in graph.stream(init, stream_mode="values"):
        final = ev
        if on_event:
            on_event(ev)
    return final
