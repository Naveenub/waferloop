"""End-to-end flow driver: RTL -> synthesize -> place_route, through any FlowBackend.

By hand:  python -m adapters.open.flow --rtl a.v b.v --top top --clock-port clk --clock-period 10 Stops at the first
stage that is not "ok"; the failing StageResult is returned so a caller (an agent loop or a human) sees the structured
violations. Writes a manifest next to the results.

Reproducibility: the manifest pins the tool image (tag, image ID, the tool versions it reports) and the record carries
the output digests (netlist, GDS with its date fields masked, metrics). `--repeat N` runs the flow N times and exits 1
unless every run's manifest and outputs match.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from adapters.contract import FlowBackend, StageResult
from adapters.manifest import file_sha256, gds_digest, run_manifest
from adapters.open.common import local_path, read_text
from adapters.open.runner import SandboxPolicyError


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


def outputs(results: dict[str, StageResult]) -> dict[str, Any]:
    """Digests of what the flow produced; two reproducible runs give equal dicts."""
    out: dict[str, Any] = {}
    synth, pnr = results.get("synth"), results.get("pnr")
    if synth is not None and "netlist" in synth.artifacts:
        out["netlist_sha256"] = file_sha256(local_path(synth.artifacts["netlist"]))
    if pnr is not None:
        if "gds" in pnr.artifacts:
            out["gds_digest"] = gds_digest(local_path(pnr.artifacts["gds"]))
        out["metrics"] = dict(sorted(pnr.metrics.items()))
    return out


def _canon(v: Any) -> str:
    """Comparison form: float NaN != NaN, but a metric that is NaN in both runs must match."""
    return json.dumps(v, sort_keys=True)


def differing(a: dict, b: dict) -> list[str]:
    """What differs between two run records: "manifest" and/or the `outputs` keys."""
    diff = ["manifest"] if _canon(a["manifest"]) != _canon(b["manifest"]) else []
    keys = a["outputs"].keys() | b["outputs"].keys()
    return diff + sorted(
        k for k in keys if _canon(a["outputs"].get(k)) != _canon(b["outputs"].get(k))
    )


def describe_diff(runs: list[dict[str, Any]], keys: list[str]) -> list[str]:
    """One line per differing key with each run's value, so a failed repro can be diagnosed."""
    lines = []
    for k in keys:
        vals = [r["manifest"] if k == "manifest" else r["outputs"].get(k) for r in runs]
        lines.append(f"  {k}: " + " | ".join(_canon(v) for v in vals))
    return lines


def image_info(backend: Any) -> dict[str, Any]:
    """What actually ran: the image tag and ID plus the tool versions the image reports.

    The versions are read inside the same sandbox every stage uses, so they describe the tools the flow will execute,
    not whatever the host has. Raises RuntimeError when they cannot be read.
    """
    job = backend._job("probe")
    out = backend.runner.run(["cat", "/opt/tool-versions.txt"], job, 60, "tool-versions.log")
    text = read_text(job / "tool-versions.log").strip()
    if out.exit_code != 0 or not text:
        raise RuntimeError(
            f"cannot read /opt/tool-versions.txt from the image (exit {out.exit_code})"
        )
    image = getattr(backend.runner, "image", "")
    image_id = ""
    if image:  # a runner without an image (a test double) has no ID to pin
        docker = getattr(backend.runner, "docker", "docker")
        inspect = [docker, "image", "inspect", "--format", "{{.Id}}", image]
        proc = subprocess.run(inspect, capture_output=True, text=True, check=False)
        image_id = proc.stdout.strip() if proc.returncode == 0 else ""
        if not image_id:
            raise RuntimeError(f"cannot read the image ID of {image} (is it built? make image)")
    return {"image": image, "image_id": image_id, "tool_versions": text.splitlines()}


def record_run(
    backend: FlowBackend,
    rtl: list[str],
    top: str,
    tool_info: dict[str, Any],
    *,
    clock_port: str | None = "clk",
    clock_period_ns: float = 10.0,
    pdk: str = "sky130",
) -> dict[str, Any]:
    res = run_flow(
        backend, rtl, top, clock_port=clock_port, clock_period_ns=clock_period_ns, pdk=pdk
    )
    cfg = {"pdk": pdk, "top": top, "clock_port": clock_port, "clock_period_ns": clock_period_ns}
    tools = {
        "image": tool_info["image"],
        "image_id": tool_info["image_id"],
        "image_tools_sha256": hashlib.sha256(
            "\n".join(tool_info["tool_versions"]).encode()
        ).hexdigest(),
    }
    inputs = {Path(f).name: hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in rtl}
    return {
        "ok": flow_ok(res),
        "manifest": run_manifest(inputs, tools, cfg),
        "outputs": outputs(res),
        "stages": {k: v.model_dump() for k, v in res.items()},
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="adapters.open.flow")
    ap.add_argument("--rtl", nargs="+", required=True)
    ap.add_argument("--top", required=True)
    ap.add_argument("--clock-port", default="clk", help="use 'none' for combinational blocks")
    ap.add_argument("--clock-period", type=float, default=10.0, help="ns")
    ap.add_argument("--pdk", default="sky130", choices=["sky130", "gf180", "ihp_sg13g2"])
    ap.add_argument("--out", default="flow_result.json")
    ap.add_argument(
        "--repeat", type=int, default=1, help="run N times; exit 1 unless all runs are identical"
    )
    a = ap.parse_args(argv)
    if a.repeat < 1:
        ap.error("--repeat must be >= 1")

    from adapters.open.backend import OpenBackend  # imported late: needs the tool image

    backend = OpenBackend()
    try:
        tool_info = image_info(backend)
    except (RuntimeError, SandboxPolicyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    cp = None if a.clock_port.lower() == "none" else a.clock_port
    runs: list[dict[str, Any]] = []
    for _ in range(a.repeat):
        runs.append(
            record_run(
                backend, a.rtl, a.top, tool_info,
                clock_port=cp, clock_period_ns=a.clock_period, pdk=a.pdk,
            )
        )  # fmt: skip
        if not runs[-1]["ok"]:
            break  # a failing flow is not worth repeating
    for n, run in enumerate(runs, 1):
        if a.repeat > 1:
            print(f"run {n}/{a.repeat}")
        for k, v in run["stages"].items():
            print(f"{k:6} {v['status']:6} {v['metrics']}")
            for viol in v["violations"][:5]:
                print(f"       {viol['kind']}: {viol.get('message', '')}")
            if v["status"] != "ok" and v.get("log_uri"):
                print(f"       full log: {v['log_uri']}")
    out = {**runs[0], "image_tool_versions": tool_info["tool_versions"]}
    # Every run's manifest and output digests, so a mismatch can be read from the record alone.
    out["run_records"] = [{"manifest": r["manifest"], "outputs": r["outputs"]} for r in runs]
    ok = all(r["ok"] for r in runs)
    if a.repeat > 1:
        diff = sorted({d for r in runs[1:] for d in differing(runs[0], r)})
        out["repro"] = {"runs": len(runs), "identical": ok and len(runs) == a.repeat and not diff,
                        "differing": diff}  # fmt: skip
        ok = out["repro"]["identical"]
        print("reproducible: yes" if ok else f"NOT reproducible: {diff or 'a run failed'}")
        if diff:
            print("\n".join(describe_diff(runs, diff)))
    out["ok"] = ok
    Path(a.out).write_text(json.dumps(out, indent=2))
    print(f"wrote {a.out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
