"""Log parsers: turn raw tool output into structured violations and metrics.

Tool output is untrusted text. Parsers extract only fields matching strict patterns
and never pass free text through as instructions.
"""

import re

_MAGIC_ERR = re.compile(r"^(?P<rule>\S.*?)\s*$")
_WNS = re.compile(r"wns\s+(?P<v>-?\d+(?:\.\d+)?)", re.I)
_TNS = re.compile(r"tns\s+(?P<v>-?\d+(?:\.\d+)?)", re.I)


def parse_sta(text: str) -> dict[str, float]:
    """Extract worst and total negative slack (ns) from OpenSTA report text."""
    out: dict[str, float] = {}
    if m := _WNS.search(text):
        out["wns_ns"] = float(m["v"])
    if m := _TNS.search(text):
        out["tns_ns"] = float(m["v"])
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
    """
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
