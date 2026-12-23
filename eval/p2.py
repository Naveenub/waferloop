"""P2 eval: coverage and formal agents vs a no-agent baseline, and signoff-fixer closure rate.

    python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml --dry-run   # CI: scripted fakes
    python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml --llm       # needs the tool image
    python -m eval.p2 --suite eval/suites/p2_verify_signoff.yaml --only signoff   # fixer closure only

Gates (blueprint section 2, P2 exit):
  fixer_closure_rate     sum(closed) / sum(initial) DRC+LVS violations over cases that start dirty
  coverage_beats_baseline mean coverage of the agent > the seed testbench, and no case got worse (`--mutants N` also reports
                          mutation means; reported, not gated)
  formal_beats_baseline  agent decides more cases than one default run, with zero wrong verdicts
  false_proofs           a "proved" verdict on a case expected to fail (hard zero)
  no_tool_errors         no stage ended as tool_error (a missing sby/Verilator is an infrastructure failure, not a verdict:
                         it must not read as "formal undecided")
A real run first checks (preflight) that the image carries sby, the solvers, g++, make and Verilator, that the signoff blocks
were fetched (`make flow-<block>`), and that the suite can start enough dirty cases; it exits 2 without running anything
otherwise.
The baselines are measured in the same run (the seed testbench; one default-settings sby run), so the comparison needs no
stored numbers. Verdicts and counts always come from the tools.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

from adapters.contract import StageResult

ROOT = Path(__file__).resolve().parents[1]
# The agent packages live outside the installed distribution (as pytest's pythonpath has it).
for _sub in ("mcp/eda", "services/verify", "services/design"):
    if str(ROOT / _sub) not in sys.path:
        sys.path.insert(0, str(ROOT / _sub))
BLOCK_SRC = "tools/flows/work/{block}/src"
SMOKE = "eval/suites/rtl_to_gds_smoke.yaml"
LARGER = "eval/suites/p2_signoff_blocks.yaml"  # same schema as SMOKE; searched first


def _read(p: str) -> str:
    return (ROOT / p).read_text()


def load_suite(path: Path) -> dict[str, Any]:
    s = yaml.safe_load(path.read_text())
    for key in ("thresholds", "signoff_cases", "coverage_cases", "formal_cases"):
        if key not in s:
            raise ValueError(f"suite is missing {key!r}")
    return s


# ---- per-area runners -------------------------------------------------------------------------
def _block_rtl(block: str) -> tuple[list[str], str]:
    # LARGER first: the smoke suite's `picorv32` entry is a stub with no files.
    blocks = yaml.safe_load(_read(LARGER))["blocks"] + yaml.safe_load(_read(SMOKE))["blocks"]
    blk = next(b for b in blocks if b["name"] == block)
    src = ROOT / BLOCK_SRC.format(block=block)
    return [str(src / f) for f in blk["files"]], blk["top"]


def run_signoff(case: dict[str, Any], backend: Any, proposer: Any, max_iters: int) -> dict:
    from wl_verify.policy import authorize
    from wl_verify.signoff_fix import run_signoff_fix

    rtl, top = _block_rtl(case["block"])
    period = float(case.get("clock_period_ns", 10.0))
    syn = backend.synthesize(rtl, top, {"clock_period_ns": period})
    if syn.status != "ok":
        return {"name": case["name"], "outcome": "tool_error", "reason": "synthesis failed"}
    cfg = {
        "design_name": top,
        "clock_port": None if case["block"] == "alu32" else "clk",  # alu32 is combinational
        "clock_period_ns": period,
        "core_util": case["core_util"],
        "target_density_pct": case["target_density_pct"],
    }
    r = run_signoff_fix(
        backend, proposer, syn.artifacts["netlist"], cfg, max_iters=max_iters,
        authorize=authorize,
    )  # fmt: skip
    keys = ("outcome", "reason", "initial_total", "best_total", "closed", "attempts", "confirmed")
    return {"name": case["name"], **{k: r[k] for k in keys}}


def run_coverage(
    case: dict[str, Any], backend: Any, writer: Any, work: Path, mutants: int = 0
) -> dict:
    from wl_verify.coverage import run_coverage_loop
    from wl_verify.policy import authorize

    sources = {Path(p).name: _read(p) for p in case["rtl"]}
    r = run_coverage_loop(
        backend, writer, sources, _read(case["tb"]), case["top"], work / case["name"],
        tb_top=case.get("tb_top", "tb"), target_pct=case["target_pct"], authorize=authorize,
        mutation_max=mutants,
    )  # fmt: skip
    keys = ("outcome", "baseline_cov", "final_cov", "gain", "attempts", "mutation")
    return {"name": case["name"], **{k: r[k] for k in keys}}


def run_formal(case: dict[str, Any], backend: Any, lemmas: Any, work: Path) -> dict:
    from wl_verify.formal import run_formal_loop
    from wl_verify.policy import authorize

    common = {
        "backend": backend,
        "sources": {Path(p).name: _read(p) for p in case["rtl"]},
        "props": _read(case["props"]),
        "top": case["top"],
        "depth": case.get("depth", 20),
        "authorize": authorize,
    }
    d = work / case["name"]
    base = run_formal_loop(
        lemmas=None, work_dir=d / "base", max_attempts=1, bmc_fallback=False, **common
    )
    agent = run_formal_loop(lemmas=lemmas, work_dir=d / "agent", **common)
    return {
        "name": case["name"],
        "expect": case["expect"],
        "baseline": base["outcome"],
        "agent": agent["outcome"],
        "agent_attempts": agent["attempts"],
    }


# ---- preflight ----------------------------------------------------------------------------------
IMAGE_TOOLS = ("sby", "boolector", "z3", "g++", "make", "verilator", "verilator_coverage", "yosys")
SIGNOFF_TOOLS = ("yosys", "openroad", "magic", "klayout", "netgen")  # all the fixer arm needs
ARMS = ("signoff", "coverage", "formal")
# Gates that mean something when only some arms ran.
ARM_GATES = {"signoff": ("fixer_closure_rate", "no_tool_errors")}


def preflight(suite: dict[str, Any], backend: Any, arms: tuple[str, ...] = ARMS) -> list[str]:
    """Reasons a real run cannot produce meaningful gates (empty list = go)."""
    problems: list[str] = []
    need = suite["thresholds"]["min_dirty_signoff_cases"]
    if len(suite["signoff_cases"]) < need:
        problems.append(
            f"suite has {len(suite['signoff_cases'])} signoff cases but needs >= {need} that start dirty"
        )
    for block in sorted({c["block"] for c in suite["signoff_cases"]}):
        try:
            rtl, _ = _block_rtl(block)
        except StopIteration:
            problems.append(f"signoff block {block!r} is in neither {SMOKE} nor {LARGER}")
            continue
        if missing := [f for f in rtl if not Path(f).is_file()]:
            problems.append(f"{block}: sources missing ({missing[0]}); run `make flow-{block}`")
    job = Path(tempfile.mkdtemp(prefix="wl-p2-pre-"))
    tools = IMAGE_TOOLS if arms != ("signoff",) else SIGNOFF_TOOLS
    probe = (
        "for t in " + " ".join(tools) + '; do command -v "$t" >/dev/null || echo "MISSING:$t"; done'
    )
    out = backend.runner.run(["bash", "-c", probe], job, 120, "tools.log")
    log = (job / "tools.log").read_text(errors="replace") if (job / "tools.log").is_file() else ""
    if out.exit_code in (125, 126, 127):
        problems.append("tool image cannot be started (run `make image`; IMAGE_TAG must exist)")
    else:
        problems += [
            f"image lacks {line.split(':', 1)[1]} (set NIXPKGS_FORMAL_REV in images/tools.lock.env "
            "and rebuild with `make image`)"
            for line in log.splitlines()
            if line.startswith("MISSING:")
        ]
    return problems


# ---- aggregation and gates ----------------------------------------------------------------------
def _mean(mutations: list[dict[str, Any]], which: str) -> float | None:
    """Mean mutation score over cases where both scores exist; reported, not gated."""
    both = [
        m for m in mutations if m["seed"]["score"] is not None and m["final"]["score"] is not None
    ]
    return sum(m[which]["score"] for m in both) / len(both) if both else None


def aggregate(
    sign: list[dict], cov: list[dict], formal: list[dict], thr: dict[str, Any]
) -> dict[str, Any]:
    dirty = [r for r in sign if (r.get("initial_total") or 0) > 0]
    initial = sum(r["initial_total"] for r in dirty)
    closed = sum(r["closed"] for r in dirty)
    measured = [r for r in cov if r.get("final_cov") is not None]
    base_mean = sum(r["baseline_cov"] for r in measured) / len(measured) if measured else None
    mut = [r["mutation"] for r in cov if r.get("mutation")]
    agent_mean = sum(r["final_cov"] for r in measured) / len(measured) if measured else None

    def decided(o: str | None) -> bool:
        return o in ("proved", "counterexample")

    def wrong(r: dict, key: str) -> bool:
        return decided(r[key]) and r[key] != r["expect"]

    base_dec = sum(decided(r["baseline"]) for r in formal)
    agent_dec = sum(decided(r["agent"]) for r in formal)
    false_proofs = sum(
        r[k] == "proved" and r["expect"] == "counterexample"
        for r in formal
        for k in ("baseline", "agent")
    )
    tool_errors = sum(r.get("outcome") == "tool_error" for r in (*sign, *cov)) + sum(
        r[k] == "tool_error" for r in formal for k in ("baseline", "agent")
    )
    m = {
        "tool_errors": tool_errors,
        "signoff_cases": len(sign),
        "signoff_dirty_cases": len(dirty),
        "violations_initial": initial,
        "violations_closed": closed,
        "fixer_closure_rate": (closed / initial) if initial else None,
        "coverage_baseline_mean": base_mean,
        "coverage_agent_mean": agent_mean,
        "coverage_regressions": sum(1 for r in measured if r["final_cov"] < r["baseline_cov"]),
        "mutation_seed_mean": _mean(mut, "seed"),
        "mutation_agent_mean": _mean(mut, "final"),
        "formal_cases": len(formal),
        "formal_baseline_decided": base_dec,
        "formal_agent_decided": agent_dec,
        "formal_agent_bounded": sum(r["agent"] == "bounded" for r in formal),
        "formal_wrong_verdicts": sum(wrong(r, k) for r in formal for k in ("baseline", "agent")),
        "false_proofs": false_proofs,
    }
    gates = {
        "fixer_closure_rate": m["fixer_closure_rate"] is not None
        and m["fixer_closure_rate"] >= thr["fixer_closure_rate"]
        and len(dirty) >= thr["min_dirty_signoff_cases"],
        "coverage_beats_baseline": bool(thr["coverage_beats_baseline"])
        and agent_mean is not None
        and agent_mean > (base_mean or 0.0)
        and m["coverage_regressions"] == 0,
        "formal_beats_baseline": bool(thr["formal_beats_baseline"])
        and agent_dec > base_dec
        and m["formal_wrong_verdicts"] == 0,
        "false_proofs": false_proofs <= thr["false_proofs"],
        "no_tool_errors": tool_errors == 0,
    }
    return {"metrics": m, "gates": gates, "passed": all(gates.values())}


# ---- scripted backend for --dry-run -----------------------------------------------------------
class DryBackend:
    """Deterministic stand-in so CI exercises every loop and the gate arithmetic without tools."""

    def __init__(self) -> None:
        self.cov_runs = 0

    def synthesize(self, rtl, top, cfg):
        return StageResult(status="ok", exit_code=0, artifacts={"netlist": "dry.v"})

    def place_route(self, netlist, cfg):
        if not cfg.get("report_only", True):
            return StageResult(status="ok", exit_code=0, metrics={"drc_count": 0})
        drc = max(0, 2 * (cfg["core_util"] - 40)) + (
            4 if cfg["overrides"].get("DRT_OPT_ITERS", 1) < 64 else 0
        )
        return StageResult(
            status="fail" if drc else "ok", exit_code=0,
            metrics={"drc_count": float(drc), "lvs_error_count": 0.0, "wns_ns": 0.1},
        )  # fmt: skip

    def simulate(self, rtl, tb, cfg):
        n = Path(tb).read_text().count("op = ")
        return StageResult(
            status="ok", exit_code=0, metrics={"coverage_pct": min(100.0, 40.0 + 15.0 * n)}
        )

    def formal(self, rtl, props, cfg):
        buggy = any(p.endswith("_bug.v") for p in rtl)
        kind = (
            "formal_cex"
            if buggy
            else (
                "formal_inconclusive" if cfg["depth"] < 5 and cfg["engine"] != "abc_pdr" else None
            )
        )
        if kind:
            return StageResult(
                status="fail", exit_code=0,
                violations=[{"kind": kind, "severity": "error", "message": kind}],
            )  # fmt: skip
        return StageResult(status="ok", exit_code=0)


class _DryWriter:
    """Adds two more `op = ...` stimulus lines to the seed testbench (matches DryBackend)."""

    def write(self, tb, sources, top, tb_top, holes, note):
        return tb.replace("$display", "op = 2'd2; #1; op = 2'd3; #1; $display", 1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eval.p2")
    ap.add_argument("--suite", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--llm", action="store_true", help="use the model gateway for all proposers")
    ap.add_argument(
        "--only", choices=("signoff",), default=None,
        help="run one arm only; `signoff` measures fixer closure without sby, Verilator or an LLM",
    )  # fmt: skip
    ap.add_argument("--max-iters", type=int, default=4)
    ap.add_argument(
        "--mutants", type=int, default=0, help="mutants per testbench to score (0 = off; slow)"
    )
    ap.add_argument("--out", type=Path, default=None, help="default: eval/reports/p2_report.json")
    a = ap.parse_args(argv)
    suite = load_suite(a.suite)
    arms: tuple[str, ...] = (a.only,) if a.only else ARMS
    work = Path(tempfile.mkdtemp(prefix="wl-p2-"))

    from wl_verify.signoff_fix import PlaybookProposer

    proposer: Any = PlaybookProposer()
    writer: Any = None
    lemmas: Any = None
    if a.dry_run:
        backend: Any = DryBackend()
        writer = _DryWriter()
    else:
        from adapters.open.backend import OpenBackend

        backend = OpenBackend()
        if problems := preflight(suite, backend, arms):
            print("p2 preflight failed, nothing was run:", file=sys.stderr)
            for pr in problems:
                print(f"  - {pr}", file=sys.stderr)
            return 2
        if (
            a.llm and arms == ARMS
        ):  # coverage and formal can only improve on the baseline with a model behind them
            from rtl_fix.gateway import gateway_complete
            from wl_verify.llm import LLMLemmaWriter, LLMProposer, LLMTestbenchWriter

            complete = gateway_complete()
            proposer = LLMProposer(complete)
            writer, lemmas = LLMTestbenchWriter(complete), LLMLemmaWriter(complete)

    sign = [run_signoff(c, backend, proposer, a.max_iters) for c in suite["signoff_cases"]]
    cov = (
        [run_coverage(c, backend, writer, work, a.mutants) for c in suite["coverage_cases"]]
        if writer and "coverage" in arms
        else []
    )
    formal = (
        [run_formal(c, backend, lemmas, work) for c in suite["formal_cases"]]
        if "formal" in arms
        else []
    )
    report: dict[str, Any] = {"suite": suite["suite"], "mode": "dry-run" if a.dry_run else "real"}
    report |= {
        "arms": list(arms),
        "llm": a.llm,
        "thresholds": suite["thresholds"],
        "suite_sha256": hashlib.sha256(a.suite.read_bytes()).hexdigest(),
    }
    report |= aggregate(sign, cov, formal, suite["thresholds"])
    if a.only:  # gates of arms that did not run are not failures; only the arm's own gates count
        report["passed"] = all(report["gates"][k] for k in ARM_GATES[a.only])
    report["cases"] = {"signoff": sign, "coverage": cov, "formal": formal}
    out = a.out or (work if a.dry_run else ROOT / "eval/reports") / "p2_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    summary = {k: report[k] for k in ("suite", "mode", "arms", "metrics", "gates", "passed")}
    print(json.dumps(summary, indent=2))
    # A dry run exercises plumbing only; its numbers come from scripted fakes and gate nothing.
    return 0 if a.dry_run or report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
