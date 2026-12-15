"""Run one (block, pdk) through the design graph and score it.

Scoring is tool-derived only: `flow_ok` = a GDS exists; `drc_clean` / `lvs_clean` = the PDK's
required signoff metrics reported zero on the best trial (absent = not clean). The LLM never
scores itself.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from adapters.contract import FlowBackend
from agents.graphs.design_flow import build_design_graph, run_design
from agents.policy import Policy
from eval.harness import BlockResult
from eval.sources import SourceError, apply_edits, fetch, resolve


class BlockRunner(Protocol):
    def run(self, block: dict, pdk: str) -> BlockResult: ...


class Meter(Protocol):
    usd: float
    unpriced_calls: int


class NullFixer:
    """Baseline: no model. A rejected design stays rejected (outcome no_progress)."""

    def fix(self, sources: dict[str, str], top: str, violations: list[dict]) -> dict[str, str]:
        return {}


_FLAT = re.compile(r"[^A-Za-z0-9_.-]")


class PipelineRunner:
    def __init__(
        self,
        backend: FlowBackend,
        *,
        fixer: object | None = None,
        proposer: object | None = None,
        work_root: Path | None = None,
        cache: Path | None = None,
        max_synth_attempts: int = 4,
        max_tune_runs: int = 6,
        meter: Meter | None = None,
        persist: Callable[[str], tuple[Any, Any]] | None = None,  # run key -> (step sink, checkpointer)
    ) -> None:
        self.persist = persist
        self.meter = meter
        self.backend = backend
        self.fixer = fixer or NullFixer()
        self.proposer = proposer
        self.work_root = Path(work_root or tempfile.mkdtemp(prefix="wl-eval-"))
        self.cache = Path(cache or "work/eval-sources")
        self.max_synth, self.max_tune = max_synth_attempts, max_tune_runs
        self.cache.mkdir(parents=True, exist_ok=True)

    def run(self, block: dict, pdk: str) -> BlockResult:
        spent = self.meter.usd if self.meter else 0.0
        res = self._run(block, pdk)
        if self.meter:
            res.cost_usd = self.meter.usd - spent
        return res

    def _run(self, block: dict, pdk: str) -> BlockResult:      
        res = BlockResult(name=block["name"], pdk=pdk)
        try:
            root = fetch(block, self.cache)
            files, incs = resolve(block, root)
        except SourceError as e:
            res.stop_reason = f"source_error: {str(e)[:120]}"
            return res
        # Flat unique keys (the fix loop writes by basename), original order: SystemVerilog
        # packages must precede their users.
        rels = [*block["files"], *block.get("extra_files", [])]
        texts = {r: f.read_text(errors="replace") for r, f in zip(rels, files, strict=True)}
        try:
            res.source_edits = apply_edits(block, texts)
        except SourceError as e:
            res.stop_reason = f"source_error: {str(e)[:120]}"
            return res
        sources = {
            f"{i:03d}_{_FLAT.sub('_', r)[-100:]}": t for i, (r, t) in enumerate(texts.items())
        }

        policy = Policy(caps={"synthesize": self.max_synth, "place_route": self.max_tune})
        key = f"{self.work_root.name}/{block['name']}-{pdk}"
        rec, ckpt = self.persist(key) if self.persist else (None, None)
        graph = build_design_graph(
            self.backend, self.work_root / f"{block['name']}-{pdk}",
            synth_fixer=self.fixer, policy=policy, proposer=self.proposer,
            max_synth_attempts=self.max_synth, max_tune_runs=self.max_tune,
            recorder=rec, checkpointer=ckpt,
        )  # fmt: skip
        synth_cfg: dict = {}
        if incs:
            synth_cfg["include_dirs"] = [str(d) for d in incs]
        if block.get("defines"):
            synth_cfg["defines"] = list(block["defines"])
        if block.get("frontend"):
            synth_cfg["frontend"] = block["frontend"]
        try:
            final = run_design(graph, {
                "mode": "source", "sources": sources, "top": block["top"], "pdk": pdk,
                "clock_port": block.get("clock_port"),
                "clock_period_ns": float(block["clock_period_ns"]), "synth_cfg": synth_cfg,
            }, **({"thread_id": key} if ckpt else {}))  # fmt: skip
        except PermissionError as e:
            res.stop_reason = f"policy_denied: {e}"[:140]
            if rec:
                rec.finish("denied")
            return res
        res.stop_reason = final.get("stop_reason") or ""
        if rec:
            rec.finish("stopped" if res.stop_reason else "done")
        res.iterations = final.get("synth_attempts", 0)
        if tr := final.get("tune_result"):
            res.tune_runs = tr.runs
            res.iterations += tr.runs
            if tr.best:
                res.flow_ok = tr.best.gds
                res.drc_clean = tr.best.gds and tr.best.metrics.get("drc_clean") == 1.0
                res.lvs_clean = tr.best.gds and tr.best.metrics.get("lvs_clean") == 1.0
                res.config_hash = tr.best.config_hash
                res.wns_ns = tr.best.metrics.get("wns_ns")
                res.area_um2 = tr.best.metrics.get("area_um2")
        return res
