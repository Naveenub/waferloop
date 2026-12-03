"""Default runner for `python -m eval.harness`: OpenBackend in the sandboxed tool image.

Set WL_GATEWAY_URL (and WL_GATEWAY_KEY) to let an LLM fix synthesis errors and propose P&R settings
through the LiteLLM gateway; without it the run is the deterministic baseline (NullFixer + ladder).
"""

from __future__ import annotations

import os
from pathlib import Path

from adapters.open.backend import OpenBackend
from eval.runner import PipelineRunner


def default_runner() -> PipelineRunner:
    fixer = proposer = meter = None
    if os.environ.get("WL_GATEWAY_URL"):
        from rtl_fix.gateway import CostMeter, gateway_complete
        from rtl_fix.llm import LLMFixer

        from agents.flow_tuner.tuner import LLMProposer

        meter = CostMeter()
        complete = gateway_complete(meter=meter)
        fixer, proposer = LLMFixer(complete), LLMProposer(complete)
    return PipelineRunner(
        OpenBackend(),
        fixer=fixer,
        proposer=proposer,
        meter=meter,
        work_root=Path(os.environ.get("WAFERLOOP_WORK_ROOT", "work/flow")),
     )
