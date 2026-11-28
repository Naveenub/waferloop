"""Log parsers: turn raw tool output into structured violations and metrics.

Tool output is untrusted text. Parsers extract only fields matching strict patterns
and never pass free text through as instructions.
"""

import re

_MAGIC_ERR = re.compile(r"^(?P<rule>\S.*?)\s*$")
_WNS = re.compile(r"\bwns\s+(?:(?:max|min)\s+)?(?P<v>-?\d+(?:\.\d+)?)", re.I)
_TNS = re.compile(r"\btns\s+(?:(?:max|min)\s+)?(?P<v>-?\d+(?:\.\d+)?)", re.I)
_WORST = re.compile(r"worst slack\s+(?P<k>max|min)\s+(?P<v>-?\d+(?:\.\d+)?)", re.I)


def parse_sta(text: str) -> dict[str, float]:
    """Extract worst and total negative slack (ns) from OpenSTA report text."""
    out: dict[str, float] = {}
    if m := _WNS.search(text):
        out["wns_ns"] = float(m["v"])
    if m := _TNS.search(text):
        out["tns_ns"] = float(m["v"])
    for m in _WORST.finditer(text):
        out["setup_ws_ns" if m["k"].lower() == "max" else "hold_ws_ns"] = float(m["v"])
    return out


def parse_magic_drc(text: str) -> list[dict]:
    """Parse `drc listall why` style output: a rule line followed by coordinate lines."""
    violations: list[dict] = []
    rule: str | None = None
    coord = re.compile(
        r"^\s*(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s*$"
    )
    for line in text.splitlines():
        if not line.strip():
            continue
        if m := coord.match(line):
            if rule is not None:
                x1, y1, x2, y2 = (float(g) for g in m.groups())
                violations.append(
                    {
                        "kind": "drc",
                        "rule": rule,
                        "severity": "error",
                        "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
                        "message": rule,
                    }
                )
        elif _MAGIC_ERR.match(line) and not line.startswith(("Magic", "Using", "Loading")):
            rule = line.strip()
    return violations


def parse_netgen_lvs(text: str) -> bool:
    """True only when netgen reports the circuits match uniquely."""
    return "Circuits match uniquely." in text and "do not match" not in text.lower()


_YOSYS_ERR = re.compile(
    r"^(?:(?P<file>[^\s:]+\.s?v):(?P<line>\d+)(?:\.\d+-\d+(?:\.\d+)?)?:\s*)?ERROR:\s*(?P<msg>.*)$"
)
_YOSYS_WARN_UNDRIVEN = re.compile(
    r"^(?:.*:\s*)?Warning:\s*(?P<msg>.*(?:No driver|conflicting drivers|Replacing memory).*)$",
    re.I,
)
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_MSG_MAX = 300


def _clean(s: str) -> str:
    return _CTRL.sub("", s).strip()[:_MSG_MAX]


def parse_yosys_log(text: str) -> list[dict]:
    """Extract synthesis errors (and driver warnings) from a Yosys log as structured violations."""
    out: list[dict] = []
    for line in text.splitlines():
        if m := _YOSYS_ERR.match(line.strip()):
            out.append(
                {
                    "kind": "synth_error",
                    "severity": "error",
                    "file": m["file"] or "",
                    "line": int(m["line"]) if m["line"] else 0,
                    "message": _clean(m["msg"]),
                }
            )
        elif m := _YOSYS_WARN_UNDRIVEN.match(line.strip()):
            out.append(
                {
                    "kind": "synth_warning",
                    "severity": "warning",
                    "file": "",
                    "line": 0,
                    "message": _clean(m["msg"]),
                }
            )
    return out


_AREA = re.compile(r"Chip area for (?:top )?module\s+'\\?(?P<m>[^']+)':\s*(?P<v>\d+(?:\.\d+)?)")
_CELLS = re.compile(r"^\s*(?P<v>\d+)\s+cells\s*$", re.M)


def parse_yosys_stat(text: str, top: str) -> dict[str, float]:
    """Area (um^2) and cell count for `top` from `stat -liberty` output (last report wins)."""
    out: dict[str, float] = {}
    for m in _AREA.finditer(text):
        if m["m"] == top:
            out["area_um2"] = float(m["v"])
    cells = list(_CELLS.finditer(text))
    if cells:
        out["cell_count"] = float(cells[-1]["v"])
    return out


# LibreLane metric key -> StageResult.metrics key. Missing metrics are simply absent, never zero.
_LL_METRICS = {
    "timing__setup__ws": "wns_ns",
    "timing__setup__tns": "tns_ns",
    "timing__hold__ws": "hold_ws_ns",
    "design__instance__area": "area_um2",
    "design__core__area": "core_area_um2",
    "design__instance__utilization": "utilization",
    "magic__drc_error__count": "drc_count",
    "klayout__drc_error__count": "klayout_drc_count",
    "design__lvs_error__count": "lvs_error_count",
    "design__xor_difference__count": "xor_difference_count",
    "antenna__violating__nets": "antenna_nets",
    "route__antenna_violation__count": "route_antenna_count",
    "klayout__antenna_error__count": "klayout_antenna_count",
    "design__max_slew_violation__count": "max_slew_count",
    "design__max_cap_violation__count": "max_cap_count",
    "design__power_grid_violation__count": "pdn_violation_count",
    "design__lvs_unmatched_device__count": "lvs_unmatched_device",
    "design__lvs_unmatched_net__count": "lvs_unmatched_net",
    "design__lvs_unmatched_pin__count": "lvs_unmatched_pin",
    "design__lvs_net_difference__count": "lvs_net_difference",
    "design__lvs_device_difference__count": "lvs_device_difference",
    "design__lvs_property_fail__count": "lvs_property_fail",
}


def parse_librelane_metrics(m: dict) -> dict[str, float]:
    out = {
        dst: float(m[src])
        for src, dst in _LL_METRICS.items()
        if isinstance(m.get(src), int | float) and not isinstance(m.get(src), bool)
    }
    if isinstance(m.get("power__total"), int | float):
        out["power_mw"] = float(m["power__total"]) * 1000.0
    return out


_LL_ERR = re.compile(r"^\[ERROR\]\s*(?P<msg>.*)$")


def parse_librelane_log(text: str) -> list[dict]:
    """`[ERROR]` lines from a LibreLane flow log (message text is truncated and sanitized)."""
    return [
        {"kind": "flow_error", "severity": "error", "message": _clean(m["msg"])}
        for line in text.splitlines()
        if (m := _LL_ERR.match(line.strip()))
    ]


# ---- P2: signoff, formal, simulation and coverage parsers ---------------------------------------

_MAGIC_SPLIT = "-" * 40
_MAGIC_RULE_ID = re.compile(r"\(([\w\-]+\.[\w\-]+)")
_MAGIC_COORD = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)um\s+(-?\d+(?:\.\d+)?)um\s+(-?\d+(?:\.\d+)?)um\s+(-?\d+(?:\.\d+)?)um\s*$"
)
MAX_ITEMIZED = 500


def parse_magic_drc_report(text: str) -> list[dict]:
    """Parse LibreLane's `drc.magic.rpt` (module name, then per rule: dashes, description, dashes,
    one ` x1um y1um x2um y2um` line per marker). One violation per marker, capped at MAX_ITEMIZED.

    `rule` is the PDK rule id from the parenthesised tag (e.g. `met1.2`), or `UNKNOWN`; the
    free-text description is sanitized into `message` and is untrusted.
    """
    out: list[dict] = []
    section = "header"  # header -> rule -> data -> rule -> data ...
    rule = "UNKNOWN"
    desc = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or "[INFO]" in line:
            continue
        if _MAGIC_SPLIT in line:
            section = "rule" if section in ("header", "data") else "data"
            continue
        if section == "rule":
            desc = _clean(line)
            rule = m[1] if (m := _MAGIC_RULE_ID.search(line)) else "UNKNOWN"
        elif section == "data" and (m := _MAGIC_COORD.match(raw)):
            if len(out) < MAX_ITEMIZED:
                x1, y1, x2, y2 = (float(g) for g in m.groups())
                out.append(
                    {
                        "kind": "drc",
                        "rule": rule,
                        "severity": "error",
                        "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
                        "message": desc,
                    }
                )
    return out


_LVS_LINE = re.compile(
    r"(no matching (?:net|pin|instance|device)|mismatch|do not match|property errors?)", re.I
)


def parse_netgen_lvs_report(text: str) -> list[dict]:
    """Heuristic itemization of a Netgen LVS report: the lines that name a mismatch.

    The verdict itself comes from `parse_netgen_lvs` (never from these lines). Capped and sanitized.
    """
    out: list[dict] = []
    for line in text.splitlines():
        if _LVS_LINE.search(line) and len(out) < 50:
            out.append(
                {"kind": "lvs", "rule": "mismatch", "severity": "error", "message": _clean(line)}
            )
    return out


_SBY_DONE = re.compile(r"DONE \((?P<s>PASS|FAIL|UNKNOWN|TIMEOUT|ERROR), rc=(?P<rc>\d+)\)")
_SBY_ASSERT = re.compile(
    r"Assert failed in (?P<mod>[\w.$\\]+): (?P<loc>\S+?)(?: \((?P<name>[^)]+)\))?\s*$"
)
_SBY_STEP = re.compile(r"Checking (?:assertions|cover statements) in step (?P<n>\d+)")
_SBY_COVER = re.compile(
    r"(?P<k>Reached|Unreached) cover statement at (?P<loc>\S+?)(?: \((?P<name>[^)]+)\))?"
    r"(?: in step (?P<n>\d+))?\.?\s*$"
)
_SBY_INDUCTION = re.compile(r"induction failed|Induction failed", re.I)


def parse_sby_log(text: str) -> dict:
    """Parse a SymbiYosys run log.

    Returns {"verdict": PASS|FAIL|UNKNOWN|TIMEOUT|ERROR|None, "violations": [...],
    "cex_step": int|None, "reached": int, "unreached": int, "induction_failed": bool}.
    `verdict` comes only from sby's own `DONE (...)` line; None means the log never reached one.
    """
    verdict: str | None = None
    violations: list[dict] = []
    step: int | None = None
    cex_step: int | None = None
    reached = unreached = 0
    induction_failed = False
    for raw in text.splitlines():
        line = raw.strip()
        if m := _SBY_DONE.search(line):
            verdict = m["s"]
        if m := _SBY_STEP.search(line):
            step = int(m["n"])
        if m := _SBY_ASSERT.search(line):
            cex_step = step if cex_step is None else cex_step
            violations.append(
                {
                    "kind": "formal_cex",
                    "severity": "error",
                    "rule": _clean(m["name"] or ""),
                    "file": _clean(m["loc"]),
                    "line": 0,
                    "step": step if step is not None else -1,
                    "message": f"assert failed in {_clean(m['mod'])} at {_clean(m['loc'])}",
                }
            )
        elif m := _SBY_COVER.search(line):
            if m["k"] == "Reached":
                reached += 1
            else:
                unreached += 1
                violations.append(
                    {
                        "kind": "cover_unreached",
                        "severity": "error",
                        "rule": _clean(m["name"] or ""),
                        "file": _clean(m["loc"]),
                        "line": 0,
                        "message": f"cover unreachable at {_clean(m['loc'])}",
                    }
                )
        if _SBY_INDUCTION.search(line):
            induction_failed = True
    return {
        "verdict": verdict,
        "violations": violations[:MAX_ITEMIZED],
        "cex_step": cex_step,
        "reached": reached,
        "unreached": unreached,
        "induction_failed": induction_failed,
    }


_VL_DIAG = re.compile(
    r"^%(?P<lvl>Error|Fatal)(?:-\w+)?:\s*(?:(?P<file>[^\s:]+):(?P<line>\d+)(?::\d+)?:\s*)?(?P<msg>.*)$"
)


def parse_verilator_log(text: str) -> list[dict]:
    """`%Error` / `%Fatal` lines from a Verilator build or run log as structured violations."""
    out: list[dict] = []
    for line in text.splitlines():
        if m := _VL_DIAG.match(line.strip()):
            out.append(
                {
                    "kind": "sim_error",
                    "severity": "error",
                    "file": m["file"] or "",
                    "line": int(m["line"]) if m["line"] else 0,
                    "message": _clean(m["msg"]),
                }
            )
    return out[:MAX_ITEMIZED]


def parse_lcov(text: str, include: str = "") -> dict:
    """Parse an lcov `.info` file (verilator_coverage --write-info) into coverage numbers and holes.

    Only source files whose path contains `include` count (keeps the testbench out).
    Returns {"lines": (covered, total), "branches": (covered, total), "holes": [...]}; holes are
    uncovered line / branch points, capped at MAX_ITEMIZED.
    """
    lc = lt = bc = bt = 0
    holes: list[dict] = []
    sf = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("SF:"):
            sf = line[3:]
        elif line == "end_of_record":
            sf = ""
        elif include not in sf:
            continue
        elif line.startswith("DA:"):
            ln, _, hits = line[3:].partition(",")
            if ln.isdigit() and hits.split(",")[0].isdigit():
                lt += 1
                if int(hits.split(",")[0]) > 0:
                    lc += 1
                elif len(holes) < MAX_ITEMIZED:
                    holes.append({"type": "line", "file": _clean(sf), "line": int(ln)})
        elif line.startswith("BRDA:"):
            parts = line[5:].split(",")
            if len(parts) == 4 and parts[0].isdigit():
                bt += 1
                if parts[3] not in ("-", "0"):
                    bc += 1
                elif len(holes) < MAX_ITEMIZED:
                    holes.append(
                        {
                            "type": "branch",
                            "file": _clean(sf),
                            "line": int(parts[0]),
                            "branch": parts[2],
                        }
                    )
    return {"lines": (lc, lt), "branches": (bc, bt), "holes": holes}


_WL_MEAS_NAME = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
_WL_DRC = re.compile(
    r"^WL_DRC (?P<why>[^|\n]{1,300}) \| "
    r"(?P<x1>-?\d+(?:\.\d+)?) (?P<y1>-?\d+(?:\.\d+)?) "
    r"(?P<x2>-?\d+(?:\.\d+)?) (?P<y2>-?\d+(?:\.\d+)?)\s*$"
)
_WL_DRC_COUNT = re.compile(r"^WL_DRC_COUNT (?P<n>\d+)\s*$")


def parse_wl_meas(text: str, nonce: str) -> dict[str, float]:
    """Collect `WL_MEAS_<nonce> <name> <value>` lines from an ngspice log.

    The per-run nonce is what makes a measurement trustworthy: a netlist cannot forge a line it
    cannot predict. Lines with another nonce (or none) are ignored. `nan` is kept so the gate can
    fail a metric that failed to evaluate instead of silently dropping it.
    """
    pat = re.compile(rf"^WL_MEAS_{re.escape(nonce)} (?P<k>{_WL_MEAS_NAME}) (?P<v>\S+)\s*$")
    out: dict[str, float] = {}
    for line in text.splitlines():
        if not (m := pat.match(line)):
            continue
        try:
            out[m["k"]] = float(m["v"])
        except ValueError:
            continue
    return out


def parse_wl_drc(text: str) -> tuple[int | None, list[dict]]:
    """Parse the Magic script's `WL_DRC_COUNT` / `WL_DRC <rule> | x1 y1 x2 y2` output.

    Returns (count, violations). count is None when the script never printed a count, which the
    caller must treat as "DRC did not run", never as clean.
    """
    count: int | None = None
    violations: list[dict] = []
    for line in text.splitlines():
        if m := _WL_DRC_COUNT.match(line):
            count = int(m["n"])
        elif m := _WL_DRC.match(line):
            rule = _clean(m["why"])
            violations.append(
                {
                    "kind": "drc",
                    "rule": rule,
                    "severity": "error",
                    "bbox": {k: float(m[k]) for k in ("x1", "y1", "x2", "y2")},
                    "message": rule,
                }
            )
    return count, violations    
