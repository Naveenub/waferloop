"""MCP tool surface for the fab plane. Every tool is read-only: no equipment, recipe or MES writes.

Same policy hook as mcp_eda: each call passes `authorize` (OPA in production), default deny.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd
from fab_analytics import copilots, excursion, spc, wafermap

TOOL_SCHEMAS: dict[str, dict] = {
    "spc_evaluate": {"values": "list[float]", "baseline_n": "int", "rules": "list[str]"},
    "classify_wafer_map": {"wafer_map": "list[list[int]]"},
    "rank_root_causes": {"table": "str", "flag_col": "str", "factors": "list[str]"},
    "yield_attribution": {"table": "str", "yield_col": "str", "factors": "list[str]"},
    "sop_search": {"question": "str"},
}

Authorizer = Callable[[str, str, dict], bool]  # (agent, tool, args) -> allowed


def deny_all(agent: str, tool: str, args: dict) -> bool:
    return False


@dataclass
class FabServices:
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    wafer_classifier: wafermap.WaferMapClassifier | None = None
    sop_index: copilots.SopIndex | None = None


def _table(s: FabServices, name: str) -> pd.DataFrame:
    if name not in s.tables:
        raise KeyError(f"unknown table {name}")
    return s.tables[name]


def dispatch(
    svc: FabServices, agent: str, tool: str, args: dict, authorize: Authorizer = deny_all
) -> dict:
    if tool not in TOOL_SCHEMAS:
        raise KeyError(f"unknown tool {tool}")
    if set(args) != set(TOOL_SCHEMAS[tool]):
        raise ValueError(f"bad args for {tool}: expected {sorted(TOOL_SCHEMAS[tool])}")
    if not authorize(agent, tool, args):
        raise PermissionError(f"agent {agent} not permitted to call {tool}")

    if tool == "spc_evaluate":
        x = np.asarray(args["values"], dtype=float)
        n = int(args["baseline_n"])
        if not 8 <= n <= len(x):
            raise ValueError("baseline_n must be between 8 and len(values)")
        lim = spc.limits_from_baseline(x[:n])
        hits = spc.evaluate(x, lim, tuple(args["rules"]))
        return {"cl": lim.cl, "ucl": lim.ucl, "lcl": lim.lcl, "hits": [asdict(h) for h in hits]}
    if tool == "classify_wafer_map":
        if svc.wafer_classifier is None:
            raise RuntimeError("no wafer-map model loaded")
        label, conf = svc.wafer_classifier.predict_with_confidence([np.asarray(args["wafer_map"])])[
            0
        ]
        return {"label": label, "confidence": conf, "label_source": "model"}
    if tool == "rank_root_causes":
        hyps = excursion.rank_commonality(
            _table(svc, args["table"]), args["flag_col"], list(args["factors"])
        )
        return {"hypotheses": [h.model_dump() for h in hyps], "status": "proposed_not_confirmed"}
    if tool == "yield_attribution":
        items = copilots.attribute_yield_loss(
            _table(svc, args["table"]), args["yield_col"], list(args["factors"])
        )
        return {"items": [asdict(i) for i in items]}
    if svc.sop_index is None:
        raise RuntimeError("no SOP index loaded")
    a = svc.sop_index.answer(args["question"])
    return {"refused": a.refused, "text": a.text, "citations": [asdict(c) for c in a.citations]}
