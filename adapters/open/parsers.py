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
