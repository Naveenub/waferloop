"""End-to-end flow driver: RTL -> synthesize -> place_route, through any FlowBackend.

By hand:  python -m adapters.open.flow --rtl a.v b.v --top top --clock-port clk --clock-period 10
Stops at the first stage that is not "ok"; the failing StageResult is returned so a caller (an
agent loop or a human) sees the structured violations. Writes a manifest next to the results.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from adapters.contract import FlowBackend, StageResult
from adapters.manifest import run_manifest


def run_flow(
    backend: FlowBackend,
    rtl: list[str],
    top: str,
    *,
    clock_port: str | None = "clk",
    clock_period_ns: float = 10.0,
    core_util: int | None = None,
    target_density_pct: int | None = None,
    pdk: str = "sky130",
    synth_extra: dict | None = None,
) -> dict[str, StageResult]:
    """Returns {"synth": ..., "pnr": ...}; "pnr" is absent when synthesis did not pass."""
    results: dict[str, StageResult] = {}
    results["synth"] = backend.synthesize(
        rtl, top, {"clock_period_ns": clock_period_ns, "pdk": pdk, **(synth_extra or {})}
    )
    if results["synth"].status != "ok":
        return results
    results["pnr"] = backend.place_route(
        results["synth"].artifacts["netlist"],
        {
            "pdk": pdk,
            "design_name": top,
            "clock_port": clock_port,
            "clock_period_ns": clock_period_ns,
            "core_util": core_util,
            "target_density_pct": target_density_pct,
        },
    )
    return results


def flow_ok(results: dict[str, StageResult]) -> bool:
    return "pnr" in results and all(r.status == "ok" for r in results.values())


def signoff_clean(results: dict[str, StageResult]) -> tuple[bool, bool, bool]:
    """(gds, drc_clean, lvs_clean) for a flow result. Timing is NOT part of the P1 criterion."""
    pnr = results.get("pnr")
    if pnr is None or "gds" not in pnr.artifacts:
        return False, False, False
    return True, pnr.metrics.get("drc_clean") == 1.0, pnr.metrics.get("lvs_clean") == 1.0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="adapters.open.flow")
    ap.add_argument("--rtl", nargs="+", required=True)
    ap.add_argument("--top", required=True)
    ap.add_argument("--clock-port", default="clk", help="use 'none' for combinational blocks")
    ap.add_argument("--clock-period", type=float, default=10.0, help="ns")
    ap.add_argument("--pdk", default="sky130", choices=["sky130", "gf180", "ihp_sg13g2"])
    ap.add_argument("--out", default="flow_result.json")
    a = ap.parse_args(argv)

    from adapters.open.backend import OpenBackend  # imported late: needs the tool image

    cp = None if a.clock_port.lower() == "none" else a.clock_port
    res = run_flow(
        OpenBackend(), a.rtl, a.top, clock_port=cp, clock_period_ns=a.clock_period, pdk=a.pdk
    )
    cfg = {"pdk": a.pdk, "top": a.top, "clock_port": cp, "clock_period_ns": a.clock_period}
    tools = {k: v.tool_version for k, v in res.items()}
    inputs = {Path(f).name: hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in a.rtl}
    out = {
        "ok": flow_ok(res),
        "manifest": run_manifest(inputs, tools, cfg),
        "stages": {k: v.model_dump() for k, v in res.items()},
    }
    Path(a.out).write_text(json.dumps(out, indent=2))
    for k, v in res.items():
        print(f"{k:6} {v.status:6} {v.metrics}")
        for viol in v.violations[:5]:
            print(f"       {viol['kind']}: {viol.get('message', '')}")
    print(f"wrote {a.out}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
