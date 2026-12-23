"""Generate ldo.sch (Xschem) from ldo.spice so the schematic and netlist cannot drift.

The schematic is drawn, not just labelled: devices sit in functional blocks (PMOS mirror load, NMOS
input pair + tail + bias, pass device, divider), local nets are wired, and a lab_pin names every net.
`geometry_errors()` re-derives connectivity from the wires and pins alone and checks it against
ldo.spice, so a wiring slip fails without needing Xschem. Run from the repo root:
PYTHONPATH=services/analog python tools/analog/ldo/gen_sch.py
"""

from pathlib import Path

from analog_flow.hints import parse_devices

HERE = Path(__file__).parent
# symbol -> (pin offsets in netlist pin order D G S B / P M B, symbol ref, kind)
MOS = {
    "nfet": ("sky130_fd_pr/nfet_01v8.sym", [(20, -30), (-20, 0), (20, 30), (20, 0)], "nfet_01v8"),
    "pfet": ("sky130_fd_pr/pfet_01v8.sym", [(20, 30), (-20, 0), (20, -30), (20, 0)], "pfet_01v8"),
}
RES = ("sky130_fd_pr/res_xhigh_po_0p69.sym", [(0, -30), (0, 30), (-20, 0)])
PORTS = [("vin", "iopin"), ("vref", "ipin"), ("ibias", "ipin"), ("vout", "opin"), ("vss", "iopin")]


def fmt(v: float) -> str:
    return f"{v:g}"


# device -> (x, y) origin: mirror load top-left, pair below it, bias left, pass and divider right
PLACE = {
    "XM3": (100, -100), "XM4": (300, -100), "XMP": (500, -100),
    "XM1": (100, 100), "XM2": (300, 100), "XM5": (220, 230), "XM6": (60, 230),
    "XR1": (700, 0), "XR2A": (700, 60), "XR2B": (700, 120), "XR2C": (700, 180),
}  # fmt: skip
# polylines in absolute coordinates; pins that sit on a wire (or share a point) are connected
WIRES = [
    [(120, -100), (120, -160), (520, -160), (520, -100)],  # vin rail, pfet bodies tie to sources
    [(320, -100), (320, -160)],
    [(120, -70), (120, 70)],  # d1: M3 drain to M1 drain
    [(80, -100), (60, -100), (60, -40), (120, -40)],  # M3 gate to d1
    [(120, -40), (260, -40), (260, -100), (280, -100)],  # M4 gate to d1
    [(320, -70), (320, 70)],  # vg: M4 drain to M2 drain
    [(320, -20), (480, -20), (480, -100)],  # vg to the pass gate
    [(120, 130), (120, 160), (320, 160), (320, 130)],  # tail
    [(240, 160), (240, 200)],
    [(240, 230), (240, 330), (80, 330), (80, 230)],  # vss: M5 and M6 bodies to sources
    [(80, 260), (80, 330)],
    [(40, 230), (20, 230), (20, 180), (80, 180), (80, 200)],  # ibias: M6 diode
    [(200, 230), (150, 230), (150, 180), (80, 180)],  # ibias to M5 gate
    [(520, -70), (520, -50), (700, -50), (700, -30)],  # vout: pass drain to divider top
    [(680, 0), (680, 210), (700, 210)],  # resistor bodies and divider bottom to vss
]
LABEL_AT = [  # (net, point): wired nets still need a name, one per separate wire group
    ("vin", (120, -160)), ("vss", (80, 330)), ("vss", (680, 210)), ("d1", (120, -40)),
    ("vg", (320, -20)), ("tail", (240, 160)), ("ibias", (20, 180)), ("vout", (700, -50)),
]  # fmt: skip


def _pins(devs) -> list[tuple[int, int, str]]:
    out = []
    for d in devs:
        x, y = PLACE[d.name.upper()]
        offs = MOS["nfet" if "nfet" in d.model else "pfet"][1] if d.kind == "mos" else RES[1]
        out += [(x + dx, y + dy, net) for (dx, dy), net in zip(offs, d.nets, strict=True)]
    return out


def _segments(extra: set) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    extra = extra | {p for line in WIRES for p in line}  # a wire ending on a wire splits it
    segs = []
    for line in WIRES:
        for a, b in zip(line, line[1:], strict=False):
            cuts = sorted(
                (q for q in extra if q != a and q != b and _inside(q, a, b)),
                key=lambda q: abs(q[0] - a[0]) + abs(q[1] - a[1]),
            )
            pts = [a, *cuts, b]
            segs += list(zip(pts, pts[1:], strict=False))
    return segs


def _inside(q, a, b) -> bool:
    return (
        min(a[0], b[0]) <= q[0] <= max(a[0], b[0])
        and min(a[1], b[1]) <= q[1] <= max(a[1], b[1])
        and (a[0] == b[0] == q[0] or a[1] == b[1] == q[1])
    )


def _labels(pins) -> dict[tuple[int, int], str]:
    labs = {(x, y): n for x, y, n in pins if not _on_wire((x, y))}
    for net, pt in LABEL_AT:
        labs[pt] = net
    return labs


def _on_wire(q) -> bool:
    return any(_inside(q, a, b) for line in WIRES for a, b in zip(line, line[1:], strict=False))


def build() -> str:
    devs = parse_devices((HERE / "ldo.spice").read_text(), "ldo")
    pins = _pins(devs)
    labs = _labels(pins)
    out = ["v {xschem version=3.4.4 file_version=1.2}", "G {}", "K {}", "V {}", "S {}", "E {}"]
    for d in devs:
        x, y = PLACE[d.name.upper()]
        p = dict(d.params)
        if d.kind == "mos":
            sym, _, model = MOS["nfet" if "nfet" in d.model else "pfet"]
            props = (
                f"name={d.name[1:]} L={fmt(p['l'])} W={fmt(p['w'])} nf={fmt(p['nf'])} "
                f"mult={fmt(p.get('m', 1))} model={model} spiceprefix=X"
            )
        else:
            sym = RES[0]
            props = (
                f"name={d.name[1:]} L={fmt(p['l'])} model=res_xhigh_po_0p69 spiceprefix=X mult=1"
            )
        out.append(f"C {{{sym}}} {x} {y} 0 0 {{{props}}}")
    extra = {(x, y) for x, y, _ in pins} | set(labs)
    out += [f"N {a[0]} {a[1]} {b[0]} {b[1]} {{}}" for a, b in _segments(extra)]
    for (x, y), net in sorted(labs.items()):
        out.append(f"C {{devices/lab_pin.sym}} {x} {y} 0 0 {{name=l_{net}_{x}_{y} lab={net}}}")
    for k, (net, kind) in enumerate(PORTS):
        out.append(f"C {{devices/{kind}.sym}} {-300} {200 * k} 0 0 {{name=p_{net} lab={net}}}")
    return "\n".join(out) + "\n"


def geometry_errors() -> list[str]:
    """Connectivity from wires + pin positions + labels only; compared with ldo.spice."""
    devs = parse_devices((HERE / "ldo.spice").read_text(), "ldo")
    pins = _pins(devs)
    labs = _labels(pins)
    segs = _segments({(x, y) for x, y, _ in pins} | set(labs))
    parent: dict = {}

    def find(a):
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a, b in segs:
        parent[find(a)] = find(b)
    by_name: dict = {}
    for pt, net in labs.items():  # equal labels are one net, as in Xschem
        parent[find(pt)] = find(by_name.setdefault(net, pt))
    names: dict = {}
    for pt, net in labs.items():
        names.setdefault(find(pt), set()).add(net)
    errs = []
    for x, y, net in pins:
        got = names.get(find((x, y)), set())
        if got != {net}:
            errs.append(f"pin ({x},{y}) is net {net!r} but its wire carries {sorted(got)}")
    for nets in names.values():
        if len(nets) > 1:
            errs.append(f"wires short {sorted(nets)}")
    return errs


if __name__ == "__main__":
    (HERE / "ldo.sch").write_text(build())
    print("wrote", HERE / "ldo.sch")
