"""Log parsers: turn raw tool output into structured violations and metrics.

Tool output is untrusted text. Parsers extract only fields matching strict patterns
and never pass free text through as instructions.
"""

import re

_MAGIC_ERR = re.compile(r"^(?P<rule>\S.*?)\s*$")
_NUM = r"-?\d+(?:\.\d+)?"
# Line-anchored so echoed commands (`report_wns`) and design text cannot supply a value.
_WNS = re.compile(rf"^\s*wns(?:\s+max)?\s+(?P<v>{_NUM})\s*$", re.I | re.M)
_TNS = re.compile(rf"^\s*tns(?:\s+max)?\s+(?P<v>{_NUM})\s*$", re.I | re.M)
_WORST = re.compile(rf"^\s*worst slack\s+(?P<k>max|min)\s+(?P<v>{_NUM})\s*$", re.I | re.M)


def parse_sta(text: str) -> dict[str, float]:
    """Worst/total negative slack plus setup (`max`) and hold (`min`) worst slack, in ns."""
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


_LVS_BAD = (
    "do not match",
    "property errors",
    "mismatch",
    "failed pin matching",
    "top level cell failed",
)


def parse_netgen_lvs(text: str) -> bool:
    """True only when netgen reports a unique match and no property, pin or device errors.

    Netgen can match the topology and still report "There were property errors" (for example a
    wrong W); that is an LVS failure, not a pass.

    A hierarchical report (OpenRAM macro) holds one section per subcircuit, and non-matching
    subcircuits print "do not match"/"mismatch" before netgen flattens and re-compares them. When
    there is a "Final result:" line, only the last comparison (from its "Subcircuit summary:") counts.
    """
    if "Final result:" in text:
        if "property errors" in text.lower():
            return False
        text = text[max(text.rfind("Subcircuit summary:"), 0) :]
    low = text.lower()
    return "Circuits match uniquely." in text and not any(b in low for b in _LVS_BAD)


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
    # LVS error classes, antenna and electrical-rule counts (itemized for the signoff fixer).
    "design__lvs_unmatched_device__count": "lvs_unmatched_device",
    "design__lvs_unmatched_net__count": "lvs_unmatched_net",
    "design__lvs_unmatched_pin__count": "lvs_unmatched_pin",
    "design__lvs_net_difference__count": "lvs_net_difference",
    "design__lvs_device_difference__count": "lvs_device_difference",
    "design__lvs_property_fail__count": "lvs_property_fail",
    "antenna__violating__nets": "antenna_nets",
    "route__antenna_violation__count": "route_antenna_count",
    "design__max_slew_violation__count": "max_slew_count",
    "design__max_cap_violation__count": "max_cap_count",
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
# Tool output passed through by LibreLane: `[ERROR] msg` or OpenROAD's `[ERROR GRT-0116] msg`.
_LL_ERR = re.compile(r"^\[ERROR(?: [A-Z]+-\d+)?\]\s*(?P<msg>.*)$")
# LibreLane's own logger (rich): `[12:00:00] ERROR    msg   file.py:12`, wrapped lines indented.
_LL_RICH = re.compile(r"^\[\d\d:\d\d:\d\d\]\s+(?:ERROR|CRITICAL)\s+(?P<msg>.*)$")
_LL_SOURCE = re.compile(r"\s+[\w.-]+\.py:\d+$")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def parse_librelane_log(text: str) -> list[dict]:
    """Error records from a LibreLane flow log (message text is truncated and sanitized)."""
    messages: list[str] = []
    wrapping = False  # inside a rich record: indented lines continue its message
    for raw in text.splitlines():
        line = _ANSI.sub("", raw).rstrip()
        if m := _LL_RICH.match(line):
            messages.append(_LL_SOURCE.sub("", m["msg"]).strip())
            wrapping = True
        elif wrapping and line.startswith("    "):
            messages[-1] += " " + line.strip()
        else:
            wrapping = False
            if m := _LL_ERR.match(line.strip()):
                messages.append(m["msg"])
    return [
        {"kind": "flow_error", "severity": "error", "message": _clean(msg)}
        for msg in messages
        if msg != "LibreLane will now quit."
    ]


def log_tail(text: str, lines: int = 15) -> str:
    """Last non-blank lines of a log, for a failure no parser recognised."""
    kept = [_clean(_ANSI.sub("", ln)) for ln in text.splitlines() if ln.strip()]
    return "\n".join(kept[-lines:])


_WL_MEAS = re.compile(
    r"^WL_MEAS_(?P<nonce>[a-f0-9]{16,64}) (?P<k>[a-z_][a-z0-9_]{0,63}) "
    r"(?P<v>[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|[-+]?(?:nan|inf)(?:\(ind\))?)$",
    re.I,
)


def parse_wl_meas(text: str, nonce: str) -> dict[str, float]:
    """Measurements the generated testbench echoed as `WL_MEAS_<nonce> <name> <value>`.

    Only lines carrying this run's nonce count, so netlist or tool chatter cannot forge a result.
    NaN/inf come back non-finite, which the gate treats as failures. A metric reported twice
    with different values becomes NaN.
    """
    out: dict[str, float] = {}
    for line in text.splitlines():
        m = _WL_MEAS.match(line.strip())
        if not (m and m["nonce"] == nonce):
            continue
        try:
            v = float(m["v"].lower().replace("(ind)", ""))
        except ValueError:
            v = float("nan")
        if m["k"] in out and out[m["k"]] != v:
            v = float("nan")  # two different values for one metric: never trust either
        out[m["k"]] = v
    return out


_WL_DRC_COUNT = re.compile(r"^WL_DRC_COUNT (?P<n>\d+)$")
_WL_DRC = re.compile(
    r"^WL_DRC (?P<why>[^|\x00-\x1f]{1,300}) \| "
    r"(?P<x1>-?\d+) (?P<y1>-?\d+) (?P<x2>-?\d+) (?P<y2>-?\d+)$"
)


def wl_meas_tamper(text: str, nonce: str, declared: set[str] | None = None) -> list[str]:
    """Reasons the log looks forged or interfered with; empty means clean.

    The nonce has to be readable by the simulator, so it cannot by itself stop a netlist that got
    past the lint. This is the second, independent barrier. The generated testbench echoes each
    metric exactly once, so any of these is a tamper signal, never a result to merge or average:
    a `WL_MEAS_` line under another nonce or in the wrong shape, a metric echoed twice (even with
    the same value), and, when `declared` is given, a metric the testbench never echoes.
    """
    why: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("WL_MEAS_"):
            continue
        m = _WL_MEAS.match(line)
        if not m:
            why.append("malformed_measurement")
        elif m["nonce"] != nonce:
            why.append("foreign_nonce")
        elif m["k"] in seen:
            why.append("duplicate_metric")
        elif declared is not None and m["k"] not in declared:
            why.append("undeclared_metric")
        else:
            seen.add(m["k"])
    return sorted(set(why))


def parse_wl_drc(text: str) -> tuple[int | None, list[dict]]:
    """(total count or None if Magic never reported one, per-box violations)."""
    count: int | None = None
    viol: list[dict] = []
    for line in text.splitlines():
        s = line.strip()
        if m := _WL_DRC_COUNT.match(s):
            count = int(m["n"])
        elif m := _WL_DRC.match(s):
            viol.append(
                {
                    "kind": "drc",
                    "rule": _clean(m["why"]),
                    "severity": "error",
                    "bbox": {k: int(m[k]) for k in ("x1", "y1", "x2", "y2")},
                    "message": _clean(m["why"]),
                }
            )
    return count, viol


_VL = re.compile(
    r"^%(?P<sev>Error|Warning)(?:-(?P<rule>[A-Z0-9_]+))?:\s*"
    r"(?:(?P<file>[^\s:]+):(?P<line>\d+):(?:\d+:)?\s*)?(?P<msg>.*)$"
)


def parse_verilator_log(text: str) -> list[dict]:
    """Errors always; warnings only when Verilator gave them a file:line (others are noise)."""
    out: list[dict] = []
    for raw in text.splitlines():
        m = _VL.match(raw.strip())
        if not m:
            continue
        if m["sev"] == "Error":
            out.append(
                {
                    "kind": "lint_error",
                    "severity": "error",
                    "file": m["file"] or "",
                    "line": int(m["line"]) if m["line"] else 0,
                    "message": _clean(m["msg"]),
                }
            )
        elif m["file"]:
            out.append(
                {
                    "kind": "lint_warning",
                    "severity": "warning",
                    "rule": m["rule"] or "",
                    "file": m["file"],
                    "line": int(m["line"]),
                    "message": _clean(m["msg"]),
                }
            )
    return out


def parse_sim_log(text: str) -> tuple[bool, list[dict]]:
    """(passed, violations). Pass needs a `TEST PASSED` line and no `FAIL:` line; silence fails."""
    lines = [ln.strip() for ln in text.splitlines()]
    fails = [
        {"kind": "sim_fail", "severity": "error", "message": _clean(ln[5:])}
        for ln in lines
        if ln.startswith("FAIL:")
    ]
    return "TEST PASSED" in lines and not fails, fails


def signoff_flags(
    metrics: dict[str, float], drc_keys: tuple[str, ...], lvs_keys: tuple[str, ...]
) -> tuple[bool, bool]:
    """(drc_clean, lvs_clean): every required metric present AND zero. Absent is never clean."""

    def zero(keys: tuple[str, ...]) -> bool:
        return bool(keys) and all(k in metrics and metrics[k] == 0 for k in keys)

    return zero(drc_keys), zero(lvs_keys)


# ---- SymbiYosys ---------------------------------------------------------------------------------
# The verdict is sby's own `DONE (<verdict>, rc=N)` line, never a substring of design output: engine
# lines carry an `engine_N:` tag and cannot match. Conflicting or non-zero-rc PASS lines yield None.
_SBY_DONE = re.compile(
    r"^SBY(?:\s+\d{1,2}:\d{2}:\d{2})?(?:\s+\[[^\]\n]*\])?\s+"
    r"DONE \((?P<v>PASS|FAIL|UNKNOWN|TIMEOUT|ERROR)(?:,\s*rc=(?P<rc>\d+))?\)"
)
# Only the engine itself or its `.basecase` trace is a real counterexample; `.induction` failures
# are spurious induction-step traces (true but not k-inductive), never a verdict.
_SBY_ENGINE = r"^SBY\b[^\n]*?\bengine_\d+(?:\.basecase)?:\s*(?:##\s+[\d:]+\s+)?"
_SBY_STEP = re.compile(_SBY_ENGINE + r"Checking (?:assertions|cover statements) in step (?P<n>\d+)")
_SBY_ASSERT = re.compile(
    _SBY_ENGINE + r"Assert failed in (?P<mod>[^\s:]+): (?P<file>[^\s:()]+)(?::(?P<line>\d+)\S*)?"
    r"(?: \((?P<name>[^()\s]+)\))?(?: in step (?P<step>\d+))?"
)
_SBY_COVER = re.compile(
    # sby 0.58: `Reached cover statement in step N at <mod>: <file>:L.C-L.C (<name>)` and
    # `Unreached cover statement at <mod>: <file>:L.C-L.C (<name>)`; older sby: `... at <file>:L.C in step N.`
    _SBY_ENGINE + r"(?P<r>Reached|Unreached) cover statement(?: in step \d+)? at "
    r"(?:[^\s:()]+: )?(?P<file>[^\s:()]+)(?::(?P<line>\d+)\S*?)?(?: in step \d+)?"
    r"(?: \([^()\n]*\))?\.?\s*$"
)
_SBY_MAX_VIOLATIONS = 50


def parse_sby_log(text: str) -> dict:
    """verdict (PASS/FAIL/UNKNOWN/TIMEOUT/ERROR or None), violations, cex_step, reached, unreached."""
    verdicts: set[str] = set()
    pass_bad_rc = False
    step: int | None = None
    cex_step: int | None = None
    reached = unreached = 0
    violations: list[dict] = []
    for raw in text.splitlines():
        line = raw.strip()
        if m := _SBY_DONE.match(line):
            verdicts.add(m["v"])
            if m["v"] == "PASS" and m["rc"] not in (None, "0"):
                pass_bad_rc = True
        elif m := _SBY_STEP.match(line):
            step = int(m["n"])
        elif m := _SBY_ASSERT.match(line):
            s = int(m["step"]) if m["step"] else step
            if cex_step is None:
                cex_step = s
            if len(violations) < _SBY_MAX_VIOLATIONS:
                violations.append(
                    {
                        "kind": "formal_cex",
                        "severity": "error",
                        "rule": _clean(m["name"] or ""),
                        "file": _clean(m["file"]),
                        "line": int(m["line"]) if m["line"] else 0,
                        "step": s,
                        "message": f"assertion failed in {_clean(m['mod'])}",
                    }
                )
        elif m := _SBY_COVER.match(line):
            if m["r"] == "Reached":
                reached += 1
                continue
            unreached += 1
            if len(violations) < _SBY_MAX_VIOLATIONS:
                violations.append(
                    {
                        "kind": "cover_unreached",
                        "severity": "error",
                        "file": _clean(m["file"]),
                        "line": int(m["line"]) if m["line"] else 0,
                        "message": "cover statement unreachable",
                    }
                )
    verdict = next(iter(verdicts)) if len(verdicts) == 1 and not pass_bad_rc else None
    return {
        "verdict": verdict,
        "violations": violations,
        "cex_step": cex_step,
        "reached": reached,
        "unreached": unreached,
    }


# ---- lcov (verilator_coverage --write-info) -----------------------------------------------------
def parse_lcov(text: str, include: str = "") -> dict:
    """Line/branch (hit, total) for files whose `SF:` path contains `include`, plus uncovered holes."""
    lines: dict[tuple[str, int], int] = {}
    branches: dict[tuple[str, int, str], int] = {}
    cur: str | None = None
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("SF:"):
            path = s[3:]
            cur = path if include in path else None
        elif s == "end_of_record":
            cur = None
        elif cur is None:
            continue
        elif s.startswith("DA:"):
            f = s[3:].split(",")
            if len(f) >= 2 and f[0].isdigit() and f[1].isdigit():
                k = (cur, int(f[0]))
                lines[k] = max(lines.get(k, 0), int(f[1]))
        elif s.startswith("BRDA:"):
            f = s[5:].split(",")
            if len(f) == 4 and f[0].isdigit() and (f[3] == "-" or f[3].isdigit()):
                k = (cur, int(f[0]), f"{f[1]}.{f[2]}")
                branches[k] = max(branches.get(k, 0), 0 if f[3] == "-" else int(f[3]))
    holes: list[dict] = [
        {"file": f, "line": ln, "type": "line"} for (f, ln), n in lines.items() if n == 0
    ]
    holes += [
        {"file": f, "line": ln, "type": "branch", "branch": b}
        for (f, ln, b), n in branches.items()
        if n == 0
    ]
    return {
        "lines": (sum(1 for n in lines.values() if n > 0), len(lines)),
        "branches": (sum(1 for n in branches.values() if n > 0), len(branches)),
        "holes": holes,
    }


# ---- Magic DRC report ---------------------------------------------------------------------------
_MAGIC_COORD = re.compile(
    rf"^\s*({_NUM})(?:um)?\s+({_NUM})(?:um)?\s+({_NUM})(?:um)?\s+({_NUM})(?:um)?\s*$"
)
_MAGIC_RULE_ID = re.compile(r"\(([A-Za-z0-9_.\-]+)\)\s*$")
_MAGIC_MAX = 1000


def parse_magic_drc_report(text: str) -> list[dict]:
    """Itemize Magic's `drc listall why` report: rule description line, then one box per line."""
    out: list[dict] = []
    desc: str | None = None
    for line in text.splitlines():
        s = line.strip()
        if not s or set(s) == {"-"} or s.startswith("[INFO]"):
            continue
        if m := _MAGIC_COORD.match(line):
            if desc is not None and len(out) < _MAGIC_MAX:
                x1, y1, x2, y2 = (float(g) for g in m.groups())
                rid = _MAGIC_RULE_ID.search(desc)
                out.append(
                    {
                        "kind": "drc",
                        "rule": rid[1] if rid else _clean(desc),
                        "severity": "error",
                        "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
                        "message": _clean(desc),
                    }
                )
        else:
            desc = s
    return out


# ---- Netgen LVS report --------------------------------------------------------------------------
_LVS_CLASSES = (
    (re.compile(r"^no matching net\b", re.I), "unmatched_net"),
    (re.compile(r"^no matching (?:device|instance)\b", re.I), "unmatched_device"),
    (re.compile(r"^no matching pin\b", re.I), "unmatched_pin"),
    (re.compile(r"property errors", re.I), "property_fail"),
    # Headers netgen prints in a real mismatch report (checked against netgen 1.5.133).
    (re.compile(r"^NET mismatches\b"), "net_difference"),
    (re.compile(r"^DEVICE mismatches\b"), "device_difference"),
)
_LVS_COUNTS = re.compile(
    r"^Circuit 1 contains (?P<a>\d+) (?P<what>devices|nets), "
    r"Circuit 2 contains (?P<b>\d+) (?P=what)",
    re.I,
)
_LVS_MAX = 200


def parse_netgen_lvs_report(text: str) -> list[dict]:
    """Classified LVS errors from a Netgen report (empty when the report shows none)."""
    out: list[dict] = []
    for raw in text.splitlines():
        s = raw.strip()
        rule: str | None = None
        if m := _LVS_COUNTS.match(s):
            if m["a"] != m["b"]:
                rule = "device_difference" if m["what"].lower() == "devices" else "net_difference"
        else:
            rule = next((r for pat, r in _LVS_CLASSES if pat.search(s)), None)
        if rule and len(out) < _LVS_MAX:
            out.append({"kind": "lvs", "rule": rule, "severity": "error", "message": _clean(s)})
    return out
