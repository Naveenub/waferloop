"""Design-plane graph (blueprint section 10), LangGraph.

  source blocks:  synth_fix -> tune -> done            (upstream RTL; the P1 benchmark path)
  spec blocks:    spec_gate -> rtl -> testbench -> synth_fix -> tune -> done

With a `VerifyPlan` (P2, opt-in; without one the graph is exactly the above) the verify loops from
`services/verify/wl_verify` are added as gates, each only if the plan enables it:

  synth_fix -> [verify_coverage] -> [verify_formal] -> tune -> [signoff_fix] -> [ppa_sweep] -> done

Coverage and formal run after `synth_fix`, on the RTL that was actually synthesized (the synth fix loop may have 
patched it). Signoff fix and the PPA sweep start from the flow tuner's best trial. When signoff fix is on, a tuner that 
ends `exhausted` or `no_candidates` with a result in hand hands over to it instead of stopping; the fixer then owns 
the DRC/LVS verdict, confirmed by a run with the flow's own checkers on. Caller inputs (never produced by an agent): 
`tb` for coverage (spec mode gets it from the testbench node), `props` and optionally `formal_top` for formal.

Each node is a gate: any non-success outcome ends the run with `stop_reason` set, so a human or the eval harness sees 
exactly which gate stopped it. Nothing is retried outside the per-node loop caps, and no node can approve a spec: the 
spec must arrive approved by a human.

With a `reviewer` the graph ends in a `review` gate (blueprint section 9): the reviewer reads the finished state, writes 
its verdict to `review`, and a rejection stops the run with `review_rejected`.
It cannot approve without green tool results, and an approval is only a recommendation to the human release gate. A 
run that already stopped at an earlier gate is not reviewed.

Stop reasons added by the verify gates: `coverage_<outcome>` (anything but `met`), `coverage_no_testbench`, 
`formal_<outcome>` (anything but `proved`; `bounded` is evidence, not a proof), `formal_no_properties`, 
`signoff_<outcome>` (anything but `clean`/`closed`), `signoff_no_flow_result`, `ppa_no_feasible`, `ppa_no_flow_result`; 
by the reviewer: `review_rejected`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from rtl_fix.graph import Fixer, run_fix_loop

from adapters.contract import FlowBackend
from agents.flow_tuner.tuner import Proposer, TuneResult, tune
from agents.graphs.persist import recorded
from agents.policy import Policy
from agents.reviewer.agent import Reviewer
from agents.rtl.agent import RtlAgent
from agents.spec.agent import DesignSpec
from agents.testbench.agent import TestbenchAgent

if TYPE_CHECKING:  # runtime imports stay inside build_design_graph: P1 paths never load wl_verify
    from wl_verify.coverage import TbWriter
    from wl_verify.formal import LemmaWriter
    from wl_verify.signoff_fix import Proposer as SignoffProposer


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
    tb: str  # testbench text: supplied (source mode) or produced by the testbench node
    props: str  # formal properties; human-written, never produced by an agent
    formal_top: str | None  # wrapper module the properties live in (default: `top`)
    coverage: dict[str, Any]
    formal: dict[str, Any]
    signoff: dict[str, Any]
    ppa: dict[str, Any]
    review: dict[str, Any]  # the reviewer's verdict (decision, reasons, checks, concerns)
    synth_attempts: int
    synth_outcome: str
    tune_result: TuneResult | None
    stop_reason: str | None
    stages: list[str]


@dataclass(frozen=True)
class VerifyPlan:
    """Which P2 verify loops the design graph runs, and their bounds. Every loop keeps its own caps.

    Coverage runs only with a `coverage_writer`, formal only with `formal=True`, the PPA sweep only with `ppa_axes`. 
    The sweep's run cap defaults to the default `place_route` call cap of `agents.policy`, so a default sweep 
    cannot trip the policy cap mid-run.
    """

    coverage_writer: TbWriter | None = None
    coverage_target_pct: float = 90.0
    coverage_tb_top: str = "tb"
    coverage_max_attempts: int = 5
    mutants: int = 0  # mutants per testbench to score (0 = off; reported, not gated)
    formal: bool = False
    lemmas: LemmaWriter | None = None  # None: engine/depth ladder only
    formal_depth: int = 20
    signoff: bool = True
    signoff_proposer: SignoffProposer | None = None  # None: the deterministic playbook
    signoff_max_iters: int = 4
    ppa_axes: dict[str, list[Any]] | None = None
    ppa_max_runs: int = 8
    ppa_max_seconds: float = 3600.0
    ppa_patience: int = 6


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
    verify: VerifyPlan | None = None,
    reviewer: Reviewer | None = None,
    recorder: Any | None = None,  # PgStepSink-like: .step(node, update) after each node
    checkpointer: Any | None = None,  # LangGraph saver (agents.graphs.persist.pg_checkpointer)
    stepwise: bool = False,  # pause after each node (Temporal: one per call)
) -> Any:
    auth = policy.authorize
    plan = verify
    cov_writer = plan.coverage_writer if plan else None
    signoff_on = bool(plan and plan.signoff)
    ppa_axes = plan.ppa_axes if plan else None
  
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
        st, tb_path = tb_agent.run(backend, state["spec"], state["sources"], work_dir / "tb", auth)
        if st.get("outcome") not in ("clean", "fixed"):
            return {"stop_reason": f"testbench_{st.get('outcome')}"}
        out: DesignState = {"sources": st["sources"], "stages": [*state["stages"], "testbench"]}
        if tb_path:
            out["tb"] = Path(tb_path).read_text()
        return out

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
        # With the signoff fixer on, a tuner that ran out of moves but has a result hands it over;
        # an infrastructure error (or nothing to hand over) still stops here.
        handover = signoff_on and res.outcome in ("exhausted", "no_candidates") and res.best
        if res.outcome != "clean" and not handover:
            out["stop_reason"] = f"tune_{res.outcome}"
        return out

    def flow_cfg(state: DesignState) -> dict[str, Any] | None:
        """Config the verify stages continue from: the signoff fixer's best, else the tuner's."""
        if best := (state.get("signoff") or {}).get("best_cfg"):
            return dict(best)
        tr = state.get("tune_result")
        if tr is None or tr.best is None:
            return None
        return {
            "pdk": state["pdk"], "design_name": state["top"], "clock_port": state["clock_port"],
            **tr.best.cfg,
        }  # fmt: skip

    def review(state: DesignState) -> DesignState:
        assert reviewer is not None
        v = reviewer.review(state)
        out: DesignState = {"review": v.as_dict(), "stages": [*state["stages"], "review"]}
        if v.decision != "approve":
            out["stop_reason"] = "review_rejected"
        return out
  
    def ok(state: DesignState) -> str:
        return "stop" if state.get("stop_reason") else "next"

    g = StateGraph(DesignState)
    nodes: list[tuple[str, Any]] = [
        ("spec_gate", spec_gate), ("rtl", rtl), ("testbench", testbench),
        ("synth_fix", synth_fix),
    ]  # fmt: skip
    tail = ["synth_fix"]  # the chain every mode runs, in order
    if plan is not None:
        from wl_verify.coverage import run_coverage_loop
        from wl_verify.formal import run_formal_loop
        from wl_verify.ppa_sweep import Budget, sweep
        from wl_verify.signoff_fix import PlaybookProposer, run_signoff_fix

        def verify_coverage(state: DesignState) -> DesignState:
            assert cov_writer is not None
            stages = [*state.get("stages", []), "coverage"]
            if not state.get("tb"):
                return {"stages": stages, "stop_reason": "coverage_no_testbench"}
            r = run_coverage_loop(
                backend, cov_writer, state["sources"], state["tb"], state["top"],
                work_dir / "coverage", tb_top=plan.coverage_tb_top,
                target_pct=plan.coverage_target_pct, max_attempts=plan.coverage_max_attempts,
                authorize=auth, mutation_max=plan.mutants,
            )  # fmt: skip
            keys = ("outcome", "baseline_cov", "final_cov", "gain", "attempts", "mutation")
            out: DesignState = {"coverage": {k: r[k] for k in keys}, "stages": stages}
            if r["outcome"] == "met":
                out["tb"] = r["best_tb"]  # the strengthened testbench replaces the seed
            else:
                out["stop_reason"] = f"coverage_{r['outcome']}"
            return out

        def verify_formal(state: DesignState) -> DesignState:
            stages = [*state.get("stages", []), "formal"]
            if not state.get("props"):
                return {"stages": stages, "stop_reason": "formal_no_properties"}
            r = run_formal_loop(
                backend, plan.lemmas, state["sources"], state["props"],
                state.get("formal_top") or state["top"], work_dir / "formal",
                depth=plan.formal_depth, authorize=auth,
            )  # fmt: skip
            out: DesignState = {
                "formal": {k: r[k] for k in ("outcome", "attempts", "bounded_depth")},
                "stages": stages,
            }
            if r["outcome"] != "proved":
                out["stop_reason"] = f"formal_{r['outcome']}"
            return out

        def signoff_fix(state: DesignState) -> DesignState:
            stages = [*state["stages"], "signoff"]
            cfg = flow_cfg(state)
            if cfg is None:
                return {"stages": stages, "stop_reason": "signoff_no_flow_result"}
            r = run_signoff_fix(
                backend, plan.signoff_proposer or PlaybookProposer(), state["netlist"], cfg,
                max_iters=plan.signoff_max_iters, authorize=auth,
            )  # fmt: skip
            keys = (
                "outcome", "reason", "initial_total", "best_total", "closed", "attempts",
                "confirmed", "best_cfg",
            )  # fmt: skip
            out: DesignState = {"signoff": {k: r[k] for k in keys}, "stages": stages}
            if r["outcome"] not in ("clean", "closed"):
                out["stop_reason"] = f"signoff_{r['outcome']}"
            return out

        def ppa(state: DesignState) -> DesignState:
            assert ppa_axes is not None
            stages = [*state["stages"], "ppa"]
            base = flow_cfg(state)
            if base is None:
                return {"stages": stages, "stop_reason": "ppa_no_flow_result"}
            src = work_dir / "ppa" / "src"
            src.mkdir(parents=True, exist_ok=True)
            paths: list[str] = []
            for name, text in state["sources"].items():
                (src / Path(name).name).write_text(text)  # never write outside the work dir
                paths.append(str(src / Path(name).name))
            r = sweep(
                backend, paths, state["top"], base, ppa_axes,
                Budget(plan.ppa_max_runs, plan.ppa_max_seconds, plan.ppa_patience),
                authorize=auth, synth_cfg={"pdk": state["pdk"], **state.get("synth_cfg", {})},
            )  # fmt: skip
            keys = ("best", "pareto", "runs", "stopped", "elapsed_s")
            out: DesignState = {"ppa": {k: r[k] for k in keys}, "stages": stages}
            if r["best"] is None:
                out["stop_reason"] = "ppa_no_feasible"
            return out

        if cov_writer is not None:
            nodes.append(("verify_coverage", verify_coverage))
            tail.append("verify_coverage")
        if plan.formal:
            nodes.append(("verify_formal", verify_formal))
            tail.append("verify_formal")
    nodes.append(("tune", tune_node))
    tail.append("tune")
    if plan is not None:
        if signoff_on:
            nodes.append(("signoff_fix", signoff_fix))
            tail.append("signoff_fix")
        if ppa_axes is not None:
            nodes.append(("ppa_sweep", ppa))
            tail.append("ppa_sweep")
    if reviewer is not None:
        nodes.append(("review", review))
        tail.append("review")
    for name, fn in nodes:
        g.add_node(name, recorded(name, fn, recorder) if recorder else fn)
    g.add_conditional_edges(START, route, {"spec_gate": "spec_gate", "synth_fix": "synth_fix"})
    head = ["spec_gate", "rtl", "testbench", "synth_fix"]
    for src, nxt in (*zip(head, head[1:], strict=False), *zip(tail, [*tail[1:], END], strict=True)):
        g.add_conditional_edges(src, ok, {"stop": END, "next": nxt})
    return g.compile(
        checkpointer=checkpointer, interrupt_after=[n for n, _ in nodes] if stepwise else None
    )


def run_design(
    graph: Any, init: DesignState, *, thread_id: str | None = None, resume: bool = False
) -> DesignState:
    """`resume`: continue the checkpointed thread where it paused, not from `init`."""
    final: DesignState = init
    cfg = {"configurable": {"thread_id": thread_id}} if thread_id else None
    start = None if resume else {"stages": [], "stop_reason": None, **init}
    for ev in graph.stream(start, cfg, stream_mode="values"):
        final = ev
    return final
