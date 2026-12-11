"""Record P1 per-PDK clean rates (no LLM, then with one) into docs/baseline.md.

Reads `eval.harness` JSON reports. Never invents numbers: partial reports and reports whose result
count does not match the summary are rejected, and an arm that was not supplied is written as
"not run".

    python -m eval.p1_baseline --no-llm eval_p1_nollm.json [--llm eval_p1_llm.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BEGIN, END = "<!-- p1-baseline:begin -->", "<!-- p1-baseline:end -->"
MIN_BLOCKS = 20  # P1 exit criterion is stated over 20 benchmark blocks


def verdict(no_llm: dict, llm: dict | None) -> str:
    """Exit criterion: every PDK >= threshold over >= MIN_BLOCKS blocks, no human edits (either arm)."""
    thr = no_llm["threshold"]
    met, short = [], False
    for name, arm in (("no LLM", no_llm), ("with LLM", llm)):
        if arm is None:
            continue
        if any(n < MIN_BLOCKS for _, n in arm["rates"].values()):
            short = True
        elif all(c / n >= thr for c, n in arm["rates"].values()):
            met.append(name)
    if short and not met:
        return f"Exit criterion (>={thr:.0%} clean on {MIN_BLOCKS} blocks, every PDK): unmeasured (fewer than {MIN_BLOCKS} blocks per PDK)."
    if met:
        return f"Exit criterion (>={thr:.0%} clean on {MIN_BLOCKS} blocks, every PDK): MET ({', '.join(met)})."
    return f"Exit criterion (>={thr:.0%} clean on {MIN_BLOCKS} blocks, every PDK): NOT MET."


def cause(r: dict) -> str:
    """Why a (block, pdk) run is not clean, from tool-derived fields only."""
    if r["flow_ok"] and r["drc_clean"] and r["lvs_clean"]:
        return "clean"
    if not r["flow_ok"]:
        reason = (r.get("stop_reason") or "unknown").split(":")[0].strip() or "unknown"
        return f"no GDS ({reason})"
    return "+".join(k for k, ok in (("drc", r["drc_clean"]), ("lvs", r["lvs_clean"])) if not ok)


def load(path: Path, llm: bool = False) -> dict:
    doc = json.loads(path.read_text())
    s, results = doc["summary"], doc["results"]
    if s.get("llm") is not llm:
        state = {True: "an LLM", False: "no LLM"}
        got = state.get(s.get("llm"), "an unknown LLM state (old report)")
        want = "with" if llm else "without"
        raise ValueError(f"{path}: expected a run {want} an LLM, report says {got}")
    if s.get("partial"):
        raise ValueError(f"{path}: partial run (--block/--pdk filter); refusing to record")
    if s["runs"] != len(results) or not results:
        raise ValueError(f"{path}: summary runs={s['runs']} but {len(results)} results")
    rates: dict[str, tuple[int, int]] = {}
    causes: dict[str, dict[str, list[str]]] = {}
    for r in results:
        if (c := cause(r)) != "clean":
            causes.setdefault(r["pdk"], {}).setdefault(c, []).append(r.get("name", "?"))
        clean, n = rates.get(r["pdk"], (0, 0))
        clean_r = bool(r["flow_ok"] and r["drc_clean"] and r["lvs_clean"])
        rates[r["pdk"]] = (clean + clean_r, n + 1)
    return {"rates": rates, "causes": causes, "threshold": s["threshold"], "sha": s["suite_sha256"]}


def render(no_llm: dict, llm: dict | None) -> str:
    if llm and (llm["sha"] != no_llm["sha"] or llm["rates"].keys() != no_llm["rates"].keys()):
        raise ValueError("the two reports are from different suites or PDK sets")
    thr = no_llm["threshold"]

    def cell(arm: dict | None, pdk: str) -> str:
        if arm is None:
            return "not run"
        c, n = arm["rates"][pdk]
        return f"{c}/{n} = {c / n:.0%} ({'pass' if c / n >= thr else 'FAIL'})"

    lines = [
        BEGIN,
        f"Suite sha256 `{no_llm['sha'][:12]}`; gate: clean rate >= {thr:.0%} per PDK "
        "(GDS + all PDK-required DRC/LVS metrics zero).",
        "",
        "| PDK | No LLM | With LLM |",
        "| --- | --- | --- |",
    ]
    lines += [f"| {p} | {cell(no_llm, p)} | {cell(llm, p)} |" for p in no_llm["rates"]]
    lines += ["", verdict(no_llm, llm)]
    if any(no_llm["causes"].values()):
        lines += ["", "Not clean, by cause (no LLM; fix the cause, not the threshold):", ""]
        for pdk, by in no_llm["causes"].items():
            for c, names in sorted(by.items(), key=lambda kv: -len(kv[1])):
                lines.append(f"- {pdk}: {c}: {len(names)} ({', '.join(sorted(names))})")
    lines.append(END)    
    return "\n".join(lines)


def update(md: str, block: str) -> str:
    if md.count(BEGIN) != 1 or md.count(END) != 1 or md.index(BEGIN) > md.index(END):
        raise ValueError("docs/baseline.md needs exactly one p1-baseline marker pair")
    head, rest = md.split(BEGIN)
    return head + block + rest.split(END, 1)[1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eval.p1_baseline")
    ap.add_argument("--no-llm", type=Path, required=True)
    ap.add_argument("--llm", type=Path)
    ap.add_argument("--md", type=Path, default=Path("docs/baseline.md"))
    a = ap.parse_args(argv)
    try:
        block = render(load(a.no_llm), load(a.llm, llm=True) if a.llm else None)
        a.md.write_text(update(a.md.read_text(), block))
    except (ValueError, KeyError, OSError) as e:
        print(f"p1_baseline: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
