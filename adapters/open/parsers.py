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


_VL_DIAG = re.compile(
    r"^%(?P<sev>Error|Warning)(?:-(?P<code>[A-Z0-9_]+))?:\s*"
    r"(?:(?P<file>[^\s:]+\.s?v):(?P<line>\d+)(?::\d+)?:\s*)?(?P<msg>.*)$"
)


def parse_verilator_log(text: str) -> list[dict]:
    """`%Error` / `%Warning` lines from Verilator (lint or build) as structured violations."""
    out: list[dict] = []
    for line in text.splitlines():
        if not (m := _VL_DIAG.match(line.strip())):
            continue
        err = m["sev"] == "Error"
        out.append(
            {
                "kind": "lint_error" if err else "lint_warning",
                "severity": "error" if err else "warning",
                "rule": m["code"] or "",
                "file": m["file"] or "",
                "line": int(m["line"]) if m["line"] else 0,
                "message": _clean(m["msg"]),
            }
        )
    return out


_SIM_FAIL = re.compile(r"^(?:FAIL|ERROR|ASSERT(?:ION)?)\b[:\s](?P<msg>.*)$", re.I)


def parse_sim_log(text: str) -> tuple[bool, list[dict]]:
    """Testbench contract: print `TEST PASSED` once at the end, `FAIL: <why>` per mismatch.

    Passed only if the pass token is present and nothing failed. A hung or crashed simulation
    never prints it, so silence is a failure.
    """
    viols = [
        {
            "kind": "sim_fail",
            "severity": "error",
            "file": "",
            "line": 0,
            "message": _clean(m["msg"]),
        }
        for line in text.splitlines()
        if (m := _SIM_FAIL.match(line.strip()))
    ][:50]
    passed = "TEST PASSED" in text and "TEST FAILED" not in text and not viols
    return passed, viols


def signoff_flags(
    metrics: dict[str, float], drc_keys: tuple[str, ...], lvs_keys: tuple[str, ...]
) -> tuple[bool, bool]:
    """(drc_clean, lvs_clean). A required metric that is absent counts as NOT clean."""

    def clean(keys: tuple[str, ...]) -> bool:
        return bool(keys) and all(k in metrics and metrics[k] == 0 for k in keys)

    return clean(drc_keys), clean(lvs_keys)
