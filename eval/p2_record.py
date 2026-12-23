"""Record the P2 exit-criteria result from an `eval.p2` report into docs/phase-2-checklist.md.

Never invents numbers: dry-run and incomplete reports are rejected, and a criterion that the run
could not measure is written as "unmeasured", not as a pass or a miss.

    python -m eval.p2_record eval/reports/p2_report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BEGIN, END = "<!-- p2-results:begin -->", "<!-- p2-results:end -->"
NEEDED = ("mode", "metrics", "gates", "cases", "thresholds", "suite_sha256", "llm", "suite", "arms")


def load(path: Path) -> dict:
    doc = json.loads(path.read_text())
    if missing := [k for k in NEEDED if k not in doc]:
        raise ValueError(f"{path}: not a current eval.p2 report (missing {', '.join(missing)})")
    if doc["mode"] != "real":
        raise ValueError(f"{path}: {doc['mode']} run (scripted fakes); refusing to record")
    return doc


def criteria(doc: dict) -> dict[str, tuple[str, bool | None]]:
    """name -> (detail, met); met is None when the run could not measure it."""
    m, thr, g = doc["metrics"], doc["thresholds"], doc["gates"]
    out: dict[str, tuple[str, bool | None]] = {}
    infra = m["tool_errors"] > 0
    why = f"{m['tool_errors']} stage(s) ended as tool_error" if infra else ""

    need = thr["min_dirty_signoff_cases"]
    name = f"Fixer closes >={thr['fixer_closure_rate']:.0%} of DRC/LVS violations"
    if infra:
        out[name] = (why, None)
    elif m["fixer_closure_rate"] is None or m["signoff_dirty_cases"] < need:
        out[name] = (f"{m['signoff_dirty_cases']} of >={need} dirty cases started dirty", None)
    else:
        c, n = m["violations_closed"], m["violations_initial"]
        detail = f"{c}/{n} = {c / n:.0%} over {m['signoff_dirty_cases']} dirty cases"
        out[name] = (detail, g["fixer_closure_rate"])

    for name, arm, ok, detail in (
        (
            "Coverage agent beats baseline",
            "coverage",
            g["coverage_beats_baseline"],
            f"mean line coverage {m['coverage_baseline_mean']} -> {m['coverage_agent_mean']}, "
            f"{m['coverage_regressions']} regressions",
        ),
        (
            "Formal agent beats baseline",
            "formal",
            g["formal_beats_baseline"],
            f"{m['formal_baseline_decided']} -> {m['formal_agent_decided']} of "
            f"{m['formal_cases']} decided, {m['formal_wrong_verdicts']} wrong",
        ),
    ):
        if infra:
            out[name] = (why, None)
        elif arm not in doc["arms"]:
            out[name] = (f"arm not run (--only {','.join(doc['arms'])})", None)
        elif not doc["llm"] or not doc["cases"]["coverage"]:
            out[name] = ("agent arm not run (needs `make eval-p2 ARGS=--llm`)", None)
        else:
            out[name] = (detail, ok)
    skipped = infra or "formal" not in doc["arms"]
    out["No false proofs"] = (f"{m['false_proofs']}", None if skipped else g["false_proofs"])
    return out


def verdict(doc: dict) -> str:
    res = criteria(doc)
    label = "Exit criteria (fixer >=50% closure; coverage and formal agents beat baseline)"
    if any(met is None for _, met in res.values()):
        return f"{label}: unmeasured (see the rows marked unmeasured)."
    return f"{label}: {'MET' if all(met for _, met in res.values()) else 'NOT MET'}."


def render(doc: dict) -> str:
    cell = {True: "pass", False: "FAIL", None: "unmeasured"}
    lines = [
        BEGIN,
        f"Suite `{doc['suite']}` sha256 `{doc['suite_sha256'][:12]}`; real run on the tool image"
        f" ({'with' if doc['llm'] else 'without'} an LLM).",
        "",
        "| Criterion | Result | Gate |",
        "| --- | --- | --- |",
    ]
    lines += [f"| {k} | {d} | {cell[met]} |" for k, (d, met) in criteria(doc).items()]
    if doc["cases"]["signoff"]:
        lines += [
            "",
            "| Signoff case | Start | Best | Closed | Outcome |",
            "| --- | --- | --- | --- | --- |",
        ]
        for c in doc["cases"]["signoff"]:
            lines.append(
                f"| {c['name']} | {c.get('initial_total', '-')} | {c.get('best_total', '-')} "
                f"| {c.get('closed', '-')} | {c.get('outcome', '-')}"
                f"{' (' + c['reason'] + ')' if c.get('reason') else ''} |"
            )
    lines += ["", verdict(doc), END]
    return "\n".join(lines)


def update(md: str, block: str) -> str:
    if md.count(BEGIN) != 1 or md.count(END) != 1 or md.index(BEGIN) > md.index(END):
        raise ValueError("docs/phase-2-checklist.md needs exactly one p2-results marker pair")
    head, rest = md.split(BEGIN)
    return head + block + rest.split(END, 1)[1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eval.p2_record")
    ap.add_argument("report", type=Path)
    ap.add_argument("--md", type=Path, default=Path("docs/phase-2-checklist.md"))
    a = ap.parse_args(argv)
    try:
        a.md.write_text(update(a.md.read_text(), render(load(a.report))))
    except (ValueError, KeyError, OSError) as e:
        print(f"p2_record: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
