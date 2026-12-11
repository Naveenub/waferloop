"""Run the three fab copilots against a REAL model through the LiteLLM gateway.

    WL_GATEWAY_URL=http://localhost:4000 WL_GATEWAY_KEY=... make fab-copilots-live
    python -m tools.fab_real.run_copilots --require-llm      # exit 1 if any text fell back

Same simulated line as `make fab-demo`, so the facts are known: the injected ETCH-02/B fault must
rank first. Each copilot is run twice, without and with the model; the facts (outcome, ranking,
citations) must be identical, and only the prose may differ. A model text that fails verification
falls back to the template, which is recorded as `rejected_reason`, not hidden.

Prints one `COPILOTS-LIVE {...}` line: paste it into docs/phase-3-checklist.md. Exit codes:
0 ran (facts intact), 1 a fact changed or, with --require-llm, a text fell back, 2 no gateway.
"""

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import numpy as np
import pandas as pd
from fab_agents import run_fab_analyst, run_sop_copilot, run_yield_copilot
from fab_analytics import copilots
from fab_analytics.tables import build_wafer_table
from fab_ingest import MemorySink, ingest
from fab_ingest.sim import TENANT_ID, Fault, equipment_ids, simulate_line
from mcp_fab.tools import FabServices
from rtl_fix.gateway import CostMeter, gateway_complete

FAB_ID = UUID("00000000-0000-0000-0000-00000000fab2")
BASELINE_N = 50
FACTORS = ["etch_tool", "litho_tool", "dep_tool"]
SOP = """# Etch chamber seasoning
After a wet clean run seasoning recipe SEASON-03 for 25 wafers before production lots.
# Pressure alarm
If chamber pressure exceeds 20.5 mTorr stop the lot and call process engineering.
"""
SOP_QUESTION = "how many wafers do I season after a wet clean?"


def _line() -> tuple[pd.DataFrame, str]:
    out = simulate_line(40, 5, Fault("ETCH-02", "B", 60), seed=11)
    sink = MemorySink()
    ingest(out.messages, out.measurements, sink, TENANT_ID, equipment_ids())
    t = build_wafer_table(sink.topics)
    cl, sd = t["CD_nm"].iloc[:BASELINE_N].mean(), t["CD_nm"].iloc[:BASELINE_N].std()
    t["flag"] = (t["CD_nm"] - cl).abs() > 2.5 * sd
    return t, f"{str(equipment_ids()['ETCH-02'])[-4:]}/B"


def _yield_table() -> pd.DataFrame:
    rng = np.random.default_rng(3)
    tool = rng.choice(["A", "B", "C"], 300)
    y = 90 + rng.normal(0, 2, 300) - np.where(tool == "B", 4.0, 0)
    return pd.DataFrame({"yield": y, "etch": tool, "lot": rng.choice(["L1", "L2"], 300)})


def _runs(llm: Any) -> dict[str, dict]:
    t, _ = _line()
    svc = FabServices(
        tables={"w": t, "y": _yield_table()},
        sop_index=copilots.SopIndex(copilots.chunk_markdown("etch.md", SOP)),
    )
    return {
        "fab_analyst": run_fab_analyst(
            svc,
            "w",
            "flag",
            FACTORS,
            FAB_ID,
            datetime.now(UTC),
            llm=llm,
            spc_values=t["CD_nm"].tolist(),
            baseline_n=BASELINE_N,
        ),  # fmt: skip
        "yield_copilot": run_yield_copilot(svc, "y", "yield", ["etch", "lot"], llm=llm),
        "sop_copilot": run_sop_copilot(svc, SOP_QUESTION, llm=llm),
    }  # type: ignore[dict-item]


def _facts(name: str, r: dict) -> dict:
    """What an LLM must not change."""
    if name == "fab_analyst":
        top = (r["hypotheses"] or [{}])[0]
        rec = r["record"]
        return {
            "outcome": r["outcome"],
            "top": [top.get("factor"), top.get("level")],
            "status": rec["status"],
            "confirmed_by": rec["confirmed_by"],
        }
    if name == "yield_copilot":
        sig = [[i["factor"], i["level"]] for i in r["items"] if i["significant"]]
        return {"outcome": r["outcome"], "significant": sig}
    return {"outcome": r["outcome"], "cited": [c["doc_id"] for c in r["citations"]]}


def run(require_llm: bool = False) -> tuple[dict, int]:
    if not os.environ.get("WL_GATEWAY_URL"):
        return {"error": "WL_GATEWAY_URL not set"}, 2
    meter = CostMeter()
    llm = gateway_complete(meter=meter)
    try:
        llm(
            "Reply with the single word: ok"
        )  # preflight: a dead gateway is exit 2, not "every text fell back"
    except Exception as e:  # noqa: BLE001
        return {"error": f"gateway unreachable: {type(e).__name__}: {e}"}, 2
    base, live = _runs(None), _runs(llm)
    report: dict = {"model": os.environ.get("WL_GATEWAY_MODEL", "wl-coder"), "copilots": {}}
    rc = 0
    for name in base:
        src_key = "answer_source" if name == "sop_copilot" else "narrative_source"
        text_key = "answer" if name == "sop_copilot" else "narrative"
        same = _facts(name, base[name]) == _facts(name, live[name])
        accepted = live[name].get(src_key) == "llm"
        report["copilots"][name] = {
            "facts_unchanged": same, "text_source": live[name].get(src_key),
            "rejected_reason": live[name].get("rejected_reason"), "text": live[name].get(text_key),
        }  # fmt: skip
        if not same or (require_llm and not accepted):
            rc = 1
    report["llm_accepted"] = sum(c["text_source"] == "llm" for c in report["copilots"].values())
    report["usage"] = {"calls": meter.calls, "usd": round(meter.usd, 6),
                       "unpriced_calls": meter.unpriced_calls}  # fmt: skip
    return report, rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--require-llm", action="store_true", help="exit 1 if any text fell back")
    report, rc = run(ap.parse_args(argv).require_llm)
    print("COPILOTS-LIVE " + json.dumps(report, sort_keys=True))
    return rc


if __name__ == "__main__":
    sys.exit(main())
