"""Eval harness (blueprint section 11): per-PDK DRC/LVS-clean rate, iterations, PPA, claims.

Modes:
  --dry-run   validate the suite and print the plan; no tools, no network. Used by CI.
  (default)   execute every (block, pdk) through the design graph on the tool image and gate on the
              suite threshold. Exit 1 when any PDK's clean rate is below it (blocks the merge).

P1 exit criterion: eval/suites/p1_rtl_to_gds.yaml, >= 0.70 per PDK.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

_REV = re.compile(r"^[0-9a-f]{40}$")
_REQUIRED = ("name", "top", "source", "rev", "files", "clock_period_ns")


@dataclass
class BlockResult:
    name: str
    flow_ok: bool = False  # a GDS was produced
    drc_clean: bool = False
    lvs_clean: bool = False
    iterations: int = 0  # synthesis attempts + P&R trials
    cost_usd: float = 0.0  # LLM spend via the gateway CostMeter; 0.0 without an LLM
    unsupported_claims: int = 0
    claims: int = 0
    pdk: str = "sky130"
    stop_reason: str = ""
    tune_runs: int = 0
    config_hash: str = ""
    wns_ns: float | None = None
    area_um2: float | None = None
    source_edits: int = 0  # pinned suite edits applied to the upstream RTL for this run

    @property
    def clean(self) -> bool:
        return self.flow_ok and self.drc_clean and self.lvs_clean


@dataclass
class Report:
    suite: str
    results: list[BlockResult] = field(default_factory=list)
    pdks: list[str] = field(default_factory=lambda: ["sky130"])

    @property
    def gds_clean_rate(self) -> float:
        return sum(r.clean for r in self.results) / len(self.results) if self.results else 0.0

    def rate_by_pdk(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for p in self.pdks:
            rs = [r for r in self.results if r.pdk == p]
            out[p] = sum(r.clean for r in rs) / len(rs) if rs else 0.0
        return out

    @property
    def hallucinated_claim_rate(self) -> float:
        claims = sum(r.claims for r in self.results)
        return sum(r.unsupported_claims for r in self.results) / claims if claims else 0.0

    def passes(self, threshold: float) -> bool:
        """Every PDK in the suite must meet the threshold (a PDK with no results fails)."""
        return all(rate >= threshold for rate in self.rate_by_pdk().values())

    def summary(self) -> dict[str, Any]:
        return {
            "suite": self.suite,
            "runs": len(self.results),
            "gds_clean_rate": self.gds_clean_rate,
            "gds_clean_rate_by_pdk": self.rate_by_pdk(),
            "hallucinated_claim_rate": self.hallucinated_claim_rate,
            "cost_usd": sum(r.cost_usd for r in self.results),
            "mean_iterations": (
                sum(r.iterations for r in self.results) / len(self.results) if self.results else 0.0
            ),
        }


def load_suite(path: Path) -> dict:
    doc = yaml.safe_load(path.read_text())
    blocks, raw = list(doc.get("blocks", [])), path.read_bytes()
    if "extends" in doc:  # sibling suite whose blocks come first; one level, hashed together
        base = load_suite(path.parent / doc["extends"])
        blocks, raw = base["blocks"] + blocks, raw + base["sha256"].encode()
    return {
        "suite": doc.get("suite", path.stem),
        "pdks": list(doc.get("pdks", ["sky130"])),
        "gds_clean_threshold": float(doc.get("thresholds", {}).get("gds_clean_rate", 0.0)),
        "blocks": blocks,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def runnable(block: dict) -> bool:
    """Harness-driven blocks. P0 smoke blocks carry a `flow_config` and run via `make flow-<b>`."""
    return "flow_config" not in block and "files" in block


def validate_suite(cfg: dict) -> list[str]:
    """Problems that would make a run meaningless. Empty list = OK."""
    from adapters.open.pdk import PDKS

    problems: list[str] = []
    names = [b.get("name") for b in cfg["blocks"]]
    if len(set(names)) != len(names):
        problems.append("duplicate block names")
    for p in cfg["pdks"]:
        if p not in PDKS:
            problems.append(f"unknown pdk {p!r}")
    for b in cfg["blocks"]:
        if not runnable(b):
            continue
        missing = [k for k in _REQUIRED if k not in b]
        if missing:
            problems.append(f"{b.get('name')}: missing {missing}")
            continue
        if not _REV.match(str(b["rev"])):
            problems.append(f"{b['name']}: rev must be a full 40-hex commit SHA")
        if not b["files"]:
            problems.append(f"{b['name']}: no files")
        if b.get("frontend", "yosys") not in ("yosys", "slang"):
            problems.append(f"{b['name']}: bad frontend")
        for e in b.get("source_edits", []):
            if not (isinstance(e, dict) and {"file", "old", "new"} <= set(e) and e["old"]):
                problems.append(f"{b['name']}: malformed source_edits entry")
            elif e["file"] not in b["files"]:
                problems.append(f"{b['name']}: source edit targets a file not in `files`")
    return problems


def run(
    suite_path: Path,
    dry_run: bool = False,
    runner: Any = None,
    out: Path | None = None,
    only_blocks: Sequence[str] = (),
    only_pdks: Sequence[str] = (),
) -> int:
    cfg = load_suite(suite_path)
    if problems := validate_suite(cfg):
        print("invalid suite:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 2
    blocks = [
        b for b in cfg["blocks"] if runnable(b) and (not only_blocks or b["name"] in only_blocks)
    ]
    pdks = [p for p in cfg["pdks"] if not only_pdks or p in only_pdks]
    plan = [(b["name"], p) for p in pdks for b in blocks]
    if dry_run:
        plan_doc = {"suite": cfg["suite"], "blocks": len(blocks), "pdks": pdks, "runs": len(plan)}
        plan_doc["threshold"] = cfg["gds_clean_threshold"]
        print(json.dumps(plan_doc, indent=2))
        return 0
    if runner is None:
        from eval.cli_runner import default_runner

        runner = default_runner()
    report = Report(cfg["suite"], pdks=pdks)
    for p in pdks:
        for b in blocks:
            r = runner.run(b, p)
            report.results.append(r)
            print(f"{p:10} {b['name']:18} clean={r.clean!s:5} {r.stop_reason}", flush=True)
    s = report.summary()
    fixer = getattr(runner, "fixer", None)
    s["llm"] = fixer is not None and type(fixer).__name__ != "NullFixer"
    ok = report.passes(cfg["gds_clean_threshold"])
    partial = bool(only_blocks or only_pdks) or len(blocks) != len(cfg["blocks"])
    s.update(
        threshold=cfg["gds_clean_threshold"], passed=ok, suite_sha256=cfg["sha256"], partial=partial
    )
    print(json.dumps(s, indent=2))
    if out:
        out.write_text(
            json.dumps({"summary": s, "results": [asdict(r) for r in report.results]}, indent=2)
        )
    return 0 if ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eval.harness")
    ap.add_argument("--suite", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", type=Path, default=Path("eval_report.json"))
    ap.add_argument("--block", action="append", default=[])
    ap.add_argument("--pdk", action="append", default=[])
    a = ap.parse_args(argv)
    return run(a.suite, a.dry_run, out=a.out, only_blocks=a.block, only_pdks=a.pdk)


if __name__ == "__main__":
    sys.exit(main())
