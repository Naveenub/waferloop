"""Formal loop (LangGraph): prove, on "unknown" strengthen (engine, depth, lemmas), repeat.

Blueprint guardrail: "proof results are never overridden by the LLM". Concretely:
  - the verdict is whatever sby printed; the loop only ever changes *how* the tool is asked;
  - the LLM may add helper `assert`/`cover` lemmas after the original property text, never `assume`
    or `restrict` (an assumption can make anything provable), and never edit the original text;
  - a counterexample on the seed properties is final (`counterexample`): spurious ones from missing
    environment constraints go to a human, who owns assumptions;
  - a counterexample (or elaboration error) while lemmas are present discards all lemmas (a lemma
    may be the false part) and continues from the seed properties;
  - a proof counts as `proved` only if properties that declare `cover` statements can also reach
    them (vacuity check); otherwise `vacuous`;
  - when the ladder ends without a verdict, a last bounded-model-check (BMC) run on the *seed*
    properties searches deeper: a counterexample there is as final as any other (`counterexample`),
    a clean bounded run is only `bounded`, never `proved`.

Outcomes:
  proved           prove-mode PASS (and, if covers are declared, they are reachable)
  counterexample   sby found a failing assertion on the seed properties
  vacuous          prove-mode PASS but a declared cover is unreachable
  bounded          no proof, but the BMC fallback found no counterexample on the seed properties
                   up to `bounded_depth` steps; evidence, not a proof, and never counted as decided
  inconclusive     attempts exhausted, tool said unknown/timeout throughout (BMC fallback too)
  bad_input        the seed properties do not elaborate
  bad_patch        the lemma writer returned something not allowed
  tool_error       infrastructure error
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from mcp_eda.tools import Authorizer, deny_all, dispatch

from adapters.contract import FlowBackend, StageResult
from adapters.manifest import config_hash

Outcome = Literal[
    "proved",
    "counterexample",
    "vacuous",
    "bounded",
    "inconclusive",
    "bad_input",
    "bad_patch",
    "tool_error",
]
MAX_PROPS_BYTES = 256 * 1024
BMC_DEPTH_MULT = 2  # fallback BMC searches this many times deeper than the last prove attempt
# A backtick (macro, `define token pasting, `include) could assemble `assume` out of pieces the
# filter cannot see, so lemma text may not use the preprocessor at all.
_FORBIDDEN = re.compile(
    r"\bassume\b|\$assume|\brestrict\b|\$system|\bimport\s+\"DPI|`", re.I
)
_COVER = re.compile(r"\bcover\s*(?:property\s*|sequence\s*)?\(")  # also `cover property (...)`
# Escalation ladder applied on "unknown"/"timeout": (engine, depth multiplier).
LADDER: list[tuple[str, int]] = [("abc_pdr", 1), ("smtbmc_boolector", 2), ("smtbmc_z3", 2)]


class LemmaWriter(Protocol):
    def propose(
        self, props: str, sources: dict[str, str], top: str, violations: list[dict[str, Any]]
    ) -> str | None: ...


def validate_props(orig: str, new: str | None) -> str | None:
    """Reason the proposed property file is unacceptable, else None."""
    if not new or not new.strip():
        return "empty property file"
    if len(new.encode()) > MAX_PROPS_BYTES:
        return "property file too large"
    if not new.startswith(orig.rstrip()):
        return "original properties were modified (only appending is allowed)"
    if _FORBIDDEN.search(new[len(orig.rstrip()) :]):
        return "added text uses assume/restrict or another forbidden construct"
    return None


class FormalState(TypedDict, total=False):
    sources: dict[str, str]
    seed_props: str
    props: str  # candidate
    best_props: str  # last props that produced a usable verdict (starts as the seed)
    top: str
    cfg: dict[str, Any]
    attempt: int
    max_attempts: int
    seen: list[str]
    history: list[dict[str, Any]]
    last: dict[str, Any]
    lemma_added: bool
    bounded_depth: int
    outcome: Outcome | None


def _key(props: str, cfg: dict[str, Any]) -> str:
    return config_hash({"p": hashlib.sha256(props.encode()).hexdigest(), "c": cfg})


def build_graph(
    backend: FlowBackend,
    lemmas: LemmaWriter | None,
    work_dir: Path,
    agent: str = "formal",
    authorize: Authorizer = deny_all,
    check_vacuity: bool = True,
    bmc_fallback: bool = True,
) -> Any:
    def call(
        state: FormalState, props_path: Path, rtl: list[str], cfg: dict[str, Any]
    ) -> StageResult:
        return dispatch(
            backend, agent, "formal",
            {"rtl": rtl, "props": str(props_path), "cfg": cfg},
            authorize=authorize,
        )  # fmt: skip

    def prove(state: FormalState) -> FormalState:
        n = state.get("attempt", 0) + 1
        d = work_dir / f"attempt_{n:02d}"
        d.mkdir(parents=True, exist_ok=True)
        rtl = []
        for name, text in state["sources"].items():
            (d / Path(name).name).write_text(text)
            rtl.append(str(d / Path(name).name))
        props_path = d / "props.sv"
        props_path.write_text(state["props"])
        cfg = {**state["cfg"], "top": state["top"], "mode": "prove"}
        res = call(state, props_path, rtl, cfg)
        entry: dict[str, Any] = {
            "attempt": n,
            "status": res.status,
            "engine": cfg["engine"],
            "depth": cfg["depth"],
            "lemma_added": state.get("lemma_added", False),
            "kinds": sorted({v.get("kind", "") for v in res.violations}),
        }
        out: FormalState = {
            "attempt": n,
            "last": res.model_dump(),
            "history": [*state.get("history", []), entry],
            "seen": [*state.get("seen", []), _key(state["props"], state["cfg"])],
        }
        kinds = {v.get("kind") for v in res.violations}
        if res.status == "error":
            out["outcome"] = "tool_error"
        elif res.status == "ok":
            if check_vacuity and _COVER.search(state["props"]):
                cov = call(state, props_path, rtl, {**cfg, "mode": "cover"})
                entry["cover"] = cov.status
                if cov.status == "error":
                    out["outcome"] = "tool_error"
                    return out
                out["outcome"] = "proved" if cov.status == "ok" else "vacuous"
            else:
                out["outcome"] = "proved"
            out["best_props"] = state["props"]
        elif "formal_inconclusive" in kinds:
            out["best_props"] = state["props"]
        elif state["props"] != state["seed_props"]:
            # A cex or elaboration error with lemmas present may be a lemma's fault: drop them all.
            entry["lemmas_discarded"] = True
            out |= {"props": state["seed_props"], "best_props": state["seed_props"]}
            out["lemma_added"] = False
        else:
            out["outcome"] = "counterexample" if "formal_cex" in kinds else "bad_input"
        return out

    def after_prove(state: FormalState) -> str:
        if state.get("outcome"):
            return "done"
        if state["attempt"] >= state["max_attempts"]:
            return "bmc"
        return "strengthen"

    def strengthen(state: FormalState) -> FormalState:
        rung = min(state["attempt"] - 1, len(LADDER) - 1)
        engine, mult = LADDER[rung]
        cfg = {
            **state["cfg"],
            "engine": engine,
            "depth": min(500, state["cfg"]["depth"] * mult),
        }
        props, added = state["best_props"], False
        if lemmas is not None:
            new = lemmas.propose(
                state["best_props"],
                dict(state["sources"]),
                state["top"],
                list(state["last"]["violations"]),
            )
            if new is not None and new.strip() != state["best_props"].strip():
                if (why := validate_props(state["seed_props"], new)) is not None:
                    return {
                        "outcome": "bad_patch",
                        "history": [*state["history"], {"patch_rejected": why}],
                    }
                props, added = new, True
        if _key(props, cfg) in state["seen"]:
            return {"outcome": "inconclusive"}
        return {"cfg": cfg, "props": props, "lemma_added": added}

    def bmc(state: FormalState) -> FormalState:
        """No verdict from the ladder: one deeper BMC run on the seed properties (no lemmas)."""
        if not bmc_fallback:
            return {"outcome": "inconclusive"}
        depth = min(500, state["cfg"]["depth"] * BMC_DEPTH_MULT)
        d = work_dir / "bmc"
        d.mkdir(parents=True, exist_ok=True)
        rtl = []
        for name, text in state["sources"].items():
            (d / Path(name).name).write_text(text)
            rtl.append(str(d / Path(name).name))
        props_path = d / "props.sv"
        props_path.write_text(state["seed_props"])
        # abc_pdr has no BMC mode; the solver engines do.
        cfg = {"engine": "smtbmc_boolector", "depth": depth, "top": state["top"], "mode": "bmc"}
        res = call(state, props_path, rtl, cfg)
        kinds = {v.get("kind") for v in res.violations}
        entry: dict[str, Any] = {
            "bmc": res.status,
            "engine": cfg["engine"],
            "depth": depth,
            "kinds": sorted(k or "" for k in kinds),
        }
        out: FormalState = {"history": [*state["history"], entry], "last": res.model_dump()}
        if res.status == "error":
            out["outcome"] = "tool_error"
        elif res.status == "ok":
            out |= {"outcome": "bounded", "bounded_depth": depth}
        elif "formal_cex" in kinds:
            out["outcome"] = "counterexample"
        else:  # unknown, timeout or an elaboration problem: still no verdict
            out["outcome"] = "inconclusive"
        return out

    def after_strengthen(state: FormalState) -> str:
        out = state.get("outcome")
        return "bmc" if out == "inconclusive" else "done" if out else "prove"
  
    g = StateGraph(FormalState)
    g.add_node("prove", prove)
    g.add_node("strengthen", strengthen)
    g.add_node("bmc", bmc)
    g.add_node("done", lambda s: {})
    g.add_edge(START, "prove")
    g.add_conditional_edges(
        "prove",
        after_prove,
        {"done": "done", "bmc": "bmc", "strengthen": "strengthen"},
    )
    g.add_conditional_edges(
        "strengthen",
        after_strengthen,
        {"done": "done", "bmc": "bmc", "prove": "prove"},
    )
    g.add_edge("bmc", "done")
    g.add_edge("done", END)
    return g.compile()


def run_formal_loop(
    backend: FlowBackend,
    lemmas: LemmaWriter | None,
    sources: dict[str, str],
    props: str,
    top: str,
    work_dir: Path,
    engine: str = "smtbmc_boolector",
    depth: int = 20,
    max_attempts: int = 4,
    agent: str = "formal",
    authorize: Authorizer = deny_all,
    check_vacuity: bool = True,
    on_event: Callable[[dict], None] | None = None,
    bmc_fallback: bool = True,
) -> dict[str, Any]:
    """`max_attempts=1`, `lemmas=None`, `bmc_fallback=False` is the no-agent baseline: one run."""
    graph = build_graph(backend, lemmas, work_dir, agent, authorize, check_vacuity, bmc_fallback)
    init: FormalState = {
        "sources": dict(sources),
        "seed_props": props,
        "props": props,
        "best_props": props,
        "top": top,
        "cfg": {"engine": engine, "depth": depth},
        "attempt": 0,
        "max_attempts": max_attempts,
        "seen": [],
        "history": [],
        "lemma_added": False,
        "outcome": None,
    }
    final: FormalState = init
    for ev in graph.stream(init, stream_mode="values"):
        final = ev
        if on_event:
            on_event(ev)
    out = final.get("outcome")
    return {
        "outcome": out,
        "decided": out in ("proved", "counterexample"),
        "attempts": final.get("attempt", 0),
        "final_props": final.get("best_props", props),
        "bounded_depth": final.get("bounded_depth") if out == "bounded" else None,
        "history": final.get("history", []),
        "violations": final.get("last", {}).get("violations", [])
        if out == "counterexample"
        else [],
    }
