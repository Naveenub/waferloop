"""Design-plane graph (blueprint section 10), LangGraph.

  source blocks:  synth_fix -> tune -> done            (upstream RTL; the P1 benchmark path)
  spec blocks:    spec_gate -> rtl -> testbench -> synth_fix -> tune -> done

Each node is a gate: any non-success outcome ends the run with `stop_reason` set, so a human or
the eval harness sees exactly which gate stopped it. Nothing is retried outside the per-node
loop caps, and no node can approve a spec: the spec must arrive approved by a human.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from rtl_fix.graph import Fixer, run_fix_loop

from adapters.contract import FlowBackend
from agents.flow_tuner.tuner import Proposer, TuneResult, tune
from agents.policy import Policy
from agents.rtl.agent import RtlAgent
from agents.spec.agent import DesignSpec
from agents.testbench.agent import TestbenchAgent


class DesignState(TypedDict, total=False):
    mode: str  # "source" | "spec"
    sources: dict[str, str]
    top: str
    pdk: str
    clock_port: str | None
    clock_period_ns: float
    synth_cfg: dict  # include_dirs, defines, frontend
    spec: DesignSpec | None
    netlist: str
    synth_attempts: int
    synth_outcome: str
    tune_result: TuneResult | None
    stop_reason: str | None
    stages: list[str]


def build_design_graph(
    backend: FlowBackend,
    work_dir: Path,
    *,
    synth_fixer: Fixer,
    policy: Policy,
    rtl_agent: RtlAgent | None = None,
    tb_agent: TestbenchAgent | None = None,
    proposer: Proposer | None = None,
    max_synth_attempts: int = 4,
    max_tune_runs: int = 6,
) -> Any:
    auth = policy.authorize

    def route(state: DesignState) -> str:
        return "spec_gate" if state["mode"] == "spec" else "synth_fix"

    def spec_gate(state: DesignState) -> DesignState:
        spec = state.get("spec")
        if spec is None or spec.approved_by is None:
            return {"stop_reason": "spec_not_approved"}
        return {"top": spec.top, "pdk": spec.pdk, "stages": [*state.get("stages", []), "spec"]}

    def rtl(state: DesignState) -> DesignState:
        assert rtl_agent is not None and state["spec"] is not None
        st = rtl_agent.run(backend, state["spec"], work_dir / "rtl", auth)
        if st.get("outcome") not in ("clean", "fixed"):
            return {"stop_reason": f"rtl_{st.get('outcome')}"}
        return {"sources": st["sources"], "stages": [*state["stages"], "rtl"]}

    def testbench(state: DesignState) -> DesignState:
        assert tb_agent is not None and state["spec"] is not None
        st, _ = tb_agent.run(backend, state["spec"], state["sources"], work_dir / "tb", auth)
        if st.get("outcome") not in ("clean", "fixed"):
            return {"stop_reason": f"testbench_{st.get('outcome')}"}
        return {"sources": st["sources"], "stages": [*state["stages"], "testbench"]}

    def synth_fix(state: DesignState) -> DesignState:
        cfg = {
            "pdk": state["pdk"],
            "clock_period_ns": state["clock_period_ns"],
            **state.get("synth_cfg", {}),
        }
        st = run_fix_loop(
            backend, synth_fixer, state["sources"], state["top"], work_dir / "synth",
            max_synth_attempts, agent="rtl_fix", authorize=auth, cfg=cfg,
        )  # fmt: skip
        out: DesignState = {
            "synth_attempts": st.get("attempt", 0),
            "synth_outcome": str(st.get("outcome")),
            "stages": [*state.get("stages", []), "synth"],
        }
        if st.get("outcome") in ("clean", "fixed"):
            out["netlist"] = st["netlist"]
            out["sources"] = st["sources"]
        else:
            out["stop_reason"] = f"synth_{st.get('outcome')}"
        return out

    def tune_node(state: DesignState) -> DesignState:
        res = tune(
            backend, state["netlist"],
            design_name=state["top"], clock_port=state["clock_port"],
            clock_period_ns=state["clock_period_ns"], pdk=state["pdk"],
            proposer=proposer, max_runs=max_tune_runs, authorize=auth,
        )  # fmt: skip
        out: DesignState = {"tune_result": res, "stages": [*state["stages"], "tune"]}
        if res.outcome != "clean":
            out["stop_reason"] = f"tune_{res.outcome}"
        return out

    def ok(state: DesignState) -> str:
        return "stop" if state.get("stop_reason") else "next"

    g = StateGraph(DesignState)
    for name, fn in (
        ("spec_gate", spec_gate), ("rtl", rtl), ("testbench", testbench),
        ("synth_fix", synth_fix), ("tune", tune_node),
    ):  # fmt: skip
        g.add_node(name, fn)
    g.add_conditional_edges(START, route, {"spec_gate": "spec_gate", "synth_fix": "synth_fix"})
    for src, nxt in (
        ("spec_gate", "rtl"), ("rtl", "testbench"), ("testbench", "synth_fix"),
        ("synth_fix", "tune"), ("tune", END),
    ):  # fmt: skip
        g.add_conditional_edges(src, ok, {"stop": END, "next": nxt})
    return g.compile()


def run_design(graph: Any, init: DesignState) -> DesignState:
    final: DesignState = init
    for ev in graph.stream({"stages": [], "stop_reason": None, **init}, stream_mode="values"):
        final = ev
    return final
