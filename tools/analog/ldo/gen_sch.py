"""Generate ldo.sch (Xschem) from ldo.spice so the schematic and netlist cannot drift.

Every device pin gets a lab_pin on its net, no wires: Xschem joins nets by label. Run from the repo
root: PYTHONPATH=services/analog python tools/analog/ldo/gen_sch.py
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


def build() -> str:
    devs = parse_devices((HERE / "ldo.spice").read_text(), "ldo")
    out = ["v {xschem version=3.4.4 file_version=1.2}", "G {}", "K {}", "V {}", "S {}", "E {}"]
    for i, d in enumerate(devs):
        x, y = 260 * (i % 5), 200 * (i // 5)
        if d.kind == "mos":
            sym, pins, model = MOS["nfet" if "nfet" in d.model else "pfet"]
            p = dict(d.params)
            props = (
                f"name={d.name[1:]} L={fmt(p['l'])} W={fmt(p['w'])} nf={fmt(p['nf'])} "
                f"mult={fmt(p.get('m', 1))} model={model} spiceprefix=X"
            )
        else:
            sym, pins = RES
            p = dict(d.params)
            props = (
                f"name={d.name[1:]} L={fmt(p['l'])} model=res_xhigh_po_0p69 spiceprefix=X mult=1"
            )
        out.append(f"C {{{sym}}} {x} {y} 0 0 {{{props}}}")
        for (dx, dy), net in zip(pins, d.nets, strict=True):
            name = f"l_{d.name}_{dx}_{dy}"
            pin = f"C {{devices/lab_pin.sym}} {x + dx} {y + dy} 0 0"
            out.append(f"{pin} {{name={name} lab={net}}}")
    for k, (net, kind) in enumerate(PORTS):
        out.append(f"C {{devices/{kind}.sym}} {-300} {200 * k} 0 0 {{name=p_{net} lab={net}}}")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    (HERE / "ldo.sch").write_text(build())
    print("wrote", HERE / "ldo.sch")
