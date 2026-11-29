"""Spec -> RTL benchmark: approved spec in, RTL agent out, scored by a reference testbench.

Scoring is tool-derived only. A case passes when the RTL agent's lint gate ends clean/fixed AND the
case's reference testbench (which the agent never sees) runs to `TEST PASSED` on the generated RTL.

Modes:
  --dry-run   validate the suite files; no tools, no network. Used by CI.
  --golden    use each case's golden.v instead of a model: proves the reference testbenches pass on
              known-good RTL with the real tool image. Needs no gateway.
  (default)   needs WL_GATEWAY_URL (and WL_GATEWAY_KEY): the model under test writes the RTL.
Exit 1 when the pass rate is below the suite threshold.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from adapters.contract import FlowBackend
from agents.policy import Policy
from agents.spec.agent import DesignSpec, approve

APPROVER = "eval-suite"


@dataclass
class CaseResult:
    name: str
    lint_ok: bool = False
    ref_pass: bool = False
    iterations: int = 0  # lint-gate attempts
    cost_usd: float = 0.0
    stop_reason: str = ""


def load_suite(path: Path) -> dict[str, Any]:
    doc = yaml.safe_load(path.read_text())
    return {
        "suite": doc.get("suite", path.stem),
        "threshold": float(doc.get("thresholds", {}).get("ref_pass_rate", 0.0)),
        "cases": list(doc.get("cases", [])),
    }


def validate_suite(cfg: dict[str, Any], root: Path = Path(".")) -> list[str]:
    problems: list[str] = []
    names = [c.get("name") for c in cfg["cases"]]
    if not names:
        problems.append("no cases")
    if len(set(names)) != len(names):
        problems.append("duplicate case names")
    for c in cfg["cases"]:
        n = c.get("name")
        try:
            spec = DesignSpec(**{**c["spec"], "approved_by": None})
            spec.check()
        except (KeyError, TypeError, ValidationError, ValueError) as e:
            problems.append(f"{n}: bad spec: {str(e)[:120]}")
            continue
        if spec.top != n:
            problems.append(f"{n}: spec.top must equal the case name")
        for key in ("ref_tb", "golden"):
            if not (root / str(c.get(key, ""))).is_file():
                problems.append(f"{n}: missing {key} file")
        tb = root / str(c.get("ref_tb", ""))
        if tb.is_file() and not {"TEST PASSED", "FAIL:", "$finish"} <= {
            t for t in ("TEST PASSED", "FAIL:", "$finish") if t in tb.read_text()
        }:
            problems.append(f"{n}: ref_tb must print FAIL:/TEST PASSED and call $finish")
    return problems


def run_case(
    case: dict[str, Any],
    backend: FlowBackend,
    complete: Callable[[str], str],
    fixer: Any,
    work: Path,
    meter: Any = None,
    root: Path = Path("."),
) -> CaseResult:
    from agents.rtl.agent import RtlAgent  # pulls in mcp_eda; kept off the --dry-run path

    res = CaseResult(case["name"])
    spent = meter.usd if meter else 0.0
    spec = approve(DesignSpec(**{**case["spec"], "approved_by": None}), APPROVER)
    agent = RtlAgent(complete, fixer)
    try:
        st = agent.run(backend, spec, work / "rtl", Policy().authorize)
    except PermissionError as e:
        res.stop_reason = f"policy_denied: {e}"[:140]
        return res
    res.iterations = len(st.get("history", []))
    outcome = str(st.get("outcome"))
    res.lint_ok = outcome in ("clean", "fixed")
    if not res.lint_ok:
        res.stop_reason = f"rtl_{outcome}"
    else:
        d = work / "score"
        d.mkdir(parents=True, exist_ok=True)
        paths = []
        for name, text in st["sources"].items():
            (d / Path(name).name).write_text(text)
            paths.append(str(d / Path(name).name))
        sim = backend.simulate(
            paths, str((root / case["ref_tb"]).resolve()), {"pdk": spec.pdk, "tb_top": "tb"}
        )
        res.ref_pass = sim.status == "ok"
        if not res.ref_pass:
            res.stop_reason = f"ref_tb_{sim.status}"
    if meter:
        res.cost_usd = meter.usd - spent
    return res


def golden_complete(case: dict[str, Any], root: Path = Path(".")) -> Callable[[str], str]:
    body = (root / case["golden"]).read_text()
    return lambda _prompt: f"```verilog\n// file: {case['spec']['top']}.v\n{body}\n```"


class _NoFix:
    def fix(self, sources: dict[str, str], top: str, violations: list[dict]) -> dict[str, str]:
        return {}


def run(
    suite_path: Path,
    dry_run: bool = False,
    golden: bool = False,
    backend: FlowBackend | None = None,
    out: Path | None = None,
    only: Sequence[str] = (),
) -> int:
    cfg = load_suite(suite_path)
    if problems := validate_suite(cfg):
        print("invalid suite:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 2
    cases = [c for c in cfg["cases"] if not only or c["name"] in only]
    if dry_run:
        print(
            json.dumps({"suite": cfg["suite"], "cases": len(cases), "threshold": cfg["threshold"]})
        )
        return 0
    meter = None
    if not golden:
        if not os.environ.get("WL_GATEWAY_URL"):
            print("spec_bench needs WL_GATEWAY_URL (or --golden)", file=sys.stderr)
            return 2
        from rtl_fix.gateway import CostMeter, gateway_complete
        from rtl_fix.llm import LLMFixer

        meter = CostMeter()
        model = gateway_complete(meter=meter)
        fixer: Any = LLMFixer(model, stage="lint")
    if backend is None:
        from adapters.open.backend import OpenBackend

        backend = OpenBackend()
    root = Path(".")
    work_root = Path(tempfile.mkdtemp(prefix="wl-specbench-"))
    results = []
    for c in cases:
        complete = golden_complete(c, root) if golden else model
        r = run_case(
            c, backend, complete, _NoFix() if golden else fixer, work_root / c["name"], meter, root
        )
        results.append(r)
        print(f"{c['name']:12} lint={r.lint_ok!s:5} ref_pass={r.ref_pass!s:5} {r.stop_reason}")
    rate = sum(r.ref_pass for r in results) / len(results) if results else 0.0
    ok = rate >= cfg["threshold"]
    partial = len(cases) != len(cfg["cases"])
    summary = {
        "suite": cfg["suite"], "cases": len(results), "ref_pass_rate": rate,
        "threshold": cfg["threshold"], "passed": ok, "partial": partial, "golden": golden,
        "cost_usd": sum(r.cost_usd for r in results),
        "unpriced_llm_calls": meter.unpriced_calls if meter else 0,
    }  # fmt: skip
    print(json.dumps(summary, indent=2))
    if out:
        out.write_text(
            json.dumps({"summary": summary, "results": [asdict(r) for r in results]}, indent=2)
        )
    return 0 if ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eval.spec_bench")
    ap.add_argument("--suite", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--golden", action="store_true")
    ap.add_argument("--case", action="append", default=[])
    ap.add_argument("--out", type=Path, default=Path("spec_bench_report.json"))
    a = ap.parse_args(argv)
    return run(a.suite, a.dry_run, a.golden, out=a.out, only=a.case)


if __name__ == "__main__":
    sys.exit(main())
