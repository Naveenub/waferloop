"""Layout hints from a block netlist (the deterministic half of "layout assist").

Finds structures that need matched or protected layout (differential pairs, current mirrors, unit
resistor strings, wide power devices) and returns structured hints for the layout step or a human.
No LLM involved, no layout is produced.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_MOS = re.compile(r"(?:^|_)(nfet|pfet)_", re.I)
_RES = re.compile(r"_res_", re.I)
RAILS = frozenset({"0", "vss", "gnd", "vdd", "vin"})
POWER_FINGERS = 50  # nf * mult at or above this counts as a power device


@dataclass(frozen=True)
class Dev:
    name: str
    nets: tuple[str, ...]
    model: str
    params: tuple[tuple[str, float], ...]

    @property
    def kind(self) -> str:
        if _MOS.search(self.model):
            return "mos"
        return "res" if _RES.search(self.model) else "other"

    def p(self, k: str, default: float = 1.0) -> float:
        return dict(self.params).get(k, default)

    @property
    def geom(self) -> tuple[str, float, float, float, float]:
        return (self.model, self.p("w"), self.p("l"), self.p("nf"), self.p("mult"))


def parse_devices(netlist: str, subckt: str) -> list[Dev]:
    lines: list[str] = []
    for raw in netlist.splitlines():
        s = raw.strip()
        if s.startswith("+") and lines:
            lines[-1] += " " + s[1:]
        elif s and not s.startswith("*"):
            lines.append(s)
    inside = False
    devs: list[Dev] = []
    for ln in lines:
        low = ln.lower().split()
        if low[0] == ".subckt":
            inside = low[1] == subckt.lower()
        elif low[0] == ".ends":
            inside = False
        elif inside and ln[0] in "Xx":
            toks = ln.split()
            kv = [t for t in toks[1:] if "=" in t]
            plain = [t for t in toks[1:] if "=" not in t]
            params = []
            for t in kv:
                k, v = t.split("=", 1)
                try:
                    params.append((k.lower(), float(v)))
                except ValueError:
                    continue
            devs.append(
                Dev(toks[0], tuple(n.lower() for n in plain[:-1]), plain[-1], tuple(params))
            )
    return devs


def _hint(kind: str, devs: list[Dev], advice: str, nets: list[str] | None = None) -> dict:
    return {"kind": kind, "devices": [d.name for d in devs], "nets": nets or [], "advice": advice}


def layout_hints(netlist: str, subckt: str) -> list[dict]:
    devs = parse_devices(netlist, subckt)
    mos = [d for d in devs if d.kind == "mos" and len(d.nets) == 4]
    hints: list[dict] = []
    seen: set[frozenset[str]] = set()

    for i, a in enumerate(mos):
        for b in mos[i + 1 :]:
            key = frozenset((a.name, b.name))
            if key in seen or a.model != b.model:
                continue
            (da, ga, sa, _), (db, gb, sb, _) = a.nets, b.nets
            same_geom = a.geom == b.geom
            if sa == sb and sa not in RAILS and ga != gb and da != db and same_geom:
                seen.add(key)
                hints.append(
                    _hint(
                        "diff_pair",
                        [a, b],
                        "Common-centroid or interdigitated, identical orientation, dummy devices"
                        " at both ends, shared tail node routed symmetrically.",
                        [sa],
                    )
                )
            elif ga == gb and sa == sb and (da == ga) != (db == gb):
                seen.add(key)
                diode = a if da == ga else b
                other = b if diode is a else a
                ratio = other.p("w") * other.p("mult") / (diode.p("w") * diode.p("mult"))
                if same_geom:
                    advice = "Matched mirror: interdigitate, identical orientation, same L and W."
                else:
                    advice = (
                        f"Ratio mirror (about {ratio:g}:1): build from identical unit cells in the"
                        " ratio, interdigitated, same L."
                    )
                hints.append(_hint("current_mirror", [diode, other], advice, [ga]))

    res = [d for d in devs if d.kind == "res"]
    groups: dict[tuple, list[Dev]] = {}
    for r in res:
        groups.setdefault(r.geom, []).append(r)
    for grp in groups.values():
        if len(grp) >= 2:
            hints.append(
                _hint(
                    "unit_resistor_string",
                    grp,
                    "Identical unit resistors: one row, same orientation and current direction,"
                    " dummies at both ends, ratio set by segment count not by length.",
                )
            )

    for d in mos:
        if d.p("nf") * d.p("mult") >= POWER_FINGERS:
            hints.append(
                _hint(
                    "power_device",
                    [d],
                    "Wide device: strap source and drain with wide metal, many contacts, spread"
                    " fingers to even out current and heat, guard ring.",
                )
            )
    if mos:
        hints.append(
            _hint(
                "guard_rings",
                [],
                "Substrate and n-well taps around each device group; keep the analog block off"
                " noisy digital rails.",
            )
        )
    return hints
