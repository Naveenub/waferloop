"""Scripted placement and routing of the LDO: ldo.spice -> Magic Tcl -> ldo.gds (no cursor router).

Pass 1 makes each distinct device with Magic's gencell (w per finger), flattens it and saves it,
plus a 1 um calibration rect. Python then reads the saved .mag files (pin labels, bbox, units),
places every device in one row and routes each net: met1 pin -> via1 -> met2 riser -> via2 -> met3
trunk, one track per net above the row. `conflicts()` fails the build on any different-net overlap
or spacing slip, so a bad plan never reaches the GDS. Pass 2 paints the plan. DRC/LVS then run
through `AnalogBackend`.

Verified on Magic 8.3.623 + sky130A: gencell writes NO pin labels, so pins come from geometry
(see `cell_pins`): source/drain = one pin per diffusion-contact column (even/odd columns alternate;
LVS treats S/D as swappable), gate = a metal1 bus painted over the poly-contact row (a lone gate
pad is below met1 min-area at short L), body = an mcon + metal1 pad on the guard ring, resistor
P/M = the two xpolycontacts. `getcell` places the cell origin, not its bbox corner.
Run from the repo
root: PYTHONPATH=.:services/analog python tools/analog/ldo/gen_layout.py OUTDIR
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from analog_flow.hints import Dev, parse_devices

HERE = Path(__file__).parent
MAGICRC = "/opt/pdk/sky130A/libs.tech/magic/sky130A.magicrc"
GAP, PAD, RISER_W, TRACK_W, TRACK_PITCH, TRACK_Y0 = 8.0, 0.32, 0.20, 0.40, 0.80, 3.0  # um
V3_H = 0.38  # um, via2 pad height: met2 must overlap via2 by 0.085 in one direction
RES_DX = 0.22  # um, resistor P/M pin offset from the contact centre
SPACE = {"metal2": 0.14, "metal3": 0.30}
PORTS = ("vin", "vout", "vref", "ibias", "vss")


@dataclass(frozen=True)
class Rect:
    layer: str
    net: str
    x1: float
    y1: float
    x2: float
    y2: float


def parse_mag(text: str) -> list[tuple]:
    """Rects in file units: (layer, x1, y1, x2, y2)."""
    layer, rects = "", []
    for ln in text.splitlines():
        t = ln.split()
        if t[:1] == ["<<"]:
            layer = t[1]
        elif t[:1] == ["rect"] and layer and layer != "checkpaint":
            rects.append((layer, *map(int, t[1:5])))
    return rects


def cell_pins(kind: str, shapes: list[tuple], u: float):
    """-> ([(terminal, x, y)], [(layer, x1, y1, x2, y2)] to paint), file units.

    terminal is an index into the netlist pin order (mos D G S B, res P M B)."""
    by: dict[str, list[tuple]] = {}
    for r in shapes:
        by.setdefault(r[0], []).append(r[1:])
    c = lambda r: ((r[0] + r[2]) / 2, (r[1] + r[3]) / 2)  # noqa: E731
    pins, paint = [], []
    if kind == "mos":
        diff = by.get("ndiffc") or by.get("pdiffc") or []
        for i, r in enumerate(sorted(diff)):
            pins.append((2 if i % 2 == 0 else 0, *c(r)))  # S, D, S, D, ...
        pc = by.get("polycont", [])
        ring = by.get("psubdiffcont") or by.get("nsubdiffcont")
        right = c(max(ring))[0]  # centre of the right ring strip
        for row_y in sorted({r[1] for r in pc}):
            row = [r for r in pc if r[1] == row_y]
            x1, y1, x2, y2 = min(r[0] for r in row), row_y, max(r[2] for r in row), row[0][3]
            m1 = [r for r in by["metal1"]
                  if r[0] <= x2 + 12 and r[2] >= x1 - 12 and r[1] <= y2 and r[3] >= y1]  # fmt: skip
            bus = [
                min(r[0] for r in m1),
                min(r[1] for r in m1),
                max(r[2] for r in m1),
                max(r[3] for r in m1),
            ]
            bus[2] = max(bus[2], right + PAD / 2 / u)  # reach the gate pin on the right ring
            paint.append(("metal1", *bus))
            if row_y == max(r[1] for r in pc):
                pins.append((1, right, (bus[1] + bus[3]) / 2))
    else:
        ends = sorted(by["xpolycontact"], key=lambda r: r[1])
        dx = RES_DX / u  # P and M share a column: split their risers
        pins += [(0, c(ends[0])[0] - dx, c(ends[0])[1]), (1, c(ends[-1])[0] + dx, c(ends[-1])[1])]
    ring = by.get("psubdiffcont") or by.get("nsubdiffcont") or []
    left = max((r for r in ring if r[0] == min(q[0] for q in ring)), key=lambda r: r[3] - r[1])
    bx, by_ = c(left)
    h = (left[2] - left[0]) / 2  # mcon is as wide as the ring strip
    paint.append(("viali", bx - h, by_ - h, bx + h, by_ + h))
    pins.append((3 if kind == "mos" else 2, bx, by_))
    return pins, paint


def cell_key(d: Dev) -> tuple:
    return (d.model, d.p("w"), d.p("l"), d.p("nf"))


def pass1_tcl(devs: list[Dev]) -> tuple[str, dict[tuple, str]]:
    cells = {k: f"wl_dev_{i}" for i, k in enumerate(dict.fromkeys(cell_key(d) for d in devs))}
    out = ["load wl_cal -quiet", "box 0 0 1um 1um", "paint metal1", "save wl_cal"]
    for (model, w, length, nf), name in cells.items():
        params = f"w {w / nf:g} l {length:g}"
        if "nfet" in model or "pfet" in model:
            params += f" nf {nf:g} diffcov 100 polycov 100 guard 1 compatible 0"
        out += [
            f"load {name} -quiet", "box 0 0 0 0",
            f"magic::gencell sky130::{model} inst0 {params}",
            f"flatten {name}_f", f"load {name}_f", f"save {name}_f",
        ]  # fmt: skip
    return "\n".join([*out, "quit -noprompt", ""]), cells


def unit(cal: str, text: str | None = None) -> float:
    """um per file unit of `text` (default: the calibration cell itself), from the 1 um rect.

    Files carry their own `magscale n d` (default 1 1): gencell cells use `1 2`, the calibration
    cell none, so a unit is not the same size in both."""

    def scale(t: str) -> float:
        for ln in t.splitlines():
            if ln.startswith("magscale"):
                n, d = ln.split()[1:3]
                return int(n) / int(d)
        return 1.0

    u = 1.0 / max(r[3] for r in parse_mag(cal) if r[0] == "metal1")
    return u * scale(text if text is not None else cal) / scale(cal)


def fix_tcl(cells: dict[tuple, str], mags: dict[str, str], cal: str) -> str:
    """Paint each device cell's gate bus and body mcon inside the cell: Magic checks min-area per
    cell, so a bus painted in the parent would not clear the per-finger gate pads."""
    out = []
    for key, name in cells.items():
        kind = "mos" if "fet" in key[0] else "res"
        out.append(f"load {name}_f -quiet")
        uc = unit(cal, mags[name + "_f"])
        for layer, *box in cell_pins(kind, parse_mag(mags[name + "_f"]), uc)[1]:
            out += ["box " + " ".join(f"{v * uc:.4f}um" for v in box), f"paint {layer}"]
        out.append(f"save {name}_f")
    return "\n".join([*out, "quit -noprompt", ""])


def plan(devs: list[Dev], cells: dict[tuple, str], mags: dict[str, str], cal: str):
    """-> (instances [(cell, x, y)], routing [Rect], device-metal obstacles [Rect]) in um."""
    insts, pins, x = [], [], 0.0
    obstacles: list[Rect] = []
    for d in devs:
        cell = cells[cell_key(d)]
        shapes = parse_mag(mags[cell + "_f"])
        u = unit(cal, mags[cell + "_f"])
        bx, by = min(r[1] for r in shapes), min(r[2] for r in shapes)
        width = (max(r[3] for r in shapes) - bx) * u
        tpins = cell_pins(d.kind, shapes, u)[0]
        for _ in range(int(d.p("m"))):
            insts.append((cell + "_f", x - bx * u, -by * u))  # getcell places the cell origin
            obstacles += [
                Rect(r[0], "", x + (r[1] - bx) * u, (r[2] - by) * u, x + (r[3] - bx) * u,
                     (r[4] - by) * u)
                for r in shapes if r[0] in SPACE
            ]  # fmt: skip
            for k, fx, fy in tpins:
                px, py = x + (fx - bx) * u, (fy - by) * u
                pins.append(Rect("pin", d.nets[k], px, py, px, py))
            x += width + GAP
    return insts, route(pins), obstacles


def route(pins: list[Rect]) -> list[Rect]:
    top = max((p.y1 for p in pins), default=0.0)
    out: list[Rect] = []
    for i, net in enumerate(sorted({p.net for p in pins})):
        mine = [p for p in pins if p.net == net]
        ty = top + TRACK_Y0 + i * TRACK_PITCH
        xs = [p.x1 for p in mine]
        out.append(
            Rect("metal3", net, min(xs) - PAD, ty - TRACK_W / 2, max(xs) + PAD, ty + TRACK_W / 2)
        )
        for p in mine:
            out.append(
                Rect(
                    "metal2",
                    net,
                    p.x1 - RISER_W / 2,
                    p.y1 - PAD / 2,
                    p.x1 + RISER_W / 2,
                    ty + V3_H / 2,
                )
            )
            out.append(
                Rect(
                    "m2contact", net, p.x1 - PAD / 2, p.y1 - PAD / 2, p.x1 + PAD / 2, p.y1 + PAD / 2
                )
            )
            out.append(
                Rect("m3contact", net, p.x1 - PAD / 2, ty - V3_H / 2, p.x1 + PAD / 2, ty + V3_H / 2)
            )
    return out


def conflicts(rects: list[Rect], obstacles: list[Rect]) -> list[str]:
    """Different-net rects on one layer closer than the layer's spacing (stacks count as both)."""
    on = {"metal2": ("metal2", "m2contact", "m3contact"), "metal3": ("metal3", "m3contact")}
    bad = []
    for layer, space in SPACE.items():
        sh = sorted((r for r in [*rects, *obstacles] if r.layer in on[layer]), key=lambda r: r.x1)
        for i, a in enumerate(sh):
            for b in sh[i + 1 :]:
                if b.x1 > a.x2 + space:
                    break
                if a.net != b.net and (a.net or b.net):
                    dx, dy = max(b.x1 - a.x2, a.x1 - b.x2, 0), max(b.y1 - a.y2, a.y1 - b.y2, 0)
                    if (dx * dx + dy * dy) ** 0.5 < space:
                        bad.append(
                            f"{layer} {a.net or 'dev'}/{b.net or 'dev'} at {b.x1:.2f},{b.y1:.2f}"
                        )
    return bad


def pass2_tcl(insts, rects: list[Rect], ports=PORTS) -> str:
    out = ["load ldo -quiet"]
    for cell, x, y in insts:
        out += [f"getcell {cell} child 0 0 parent {x:.3f}um {y:.3f}um"]  # no box tool under -dnull
    for r in rects:
        out += [f"box {r.x1:.3f}um {r.y1:.3f}um {r.x2:.3f}um {r.y2:.3f}um", f"paint {r.layer}"]
        if r.layer == "metal3":
            out += [f"label {r.net} c metal3"]
            if r.net in ports:
                out += ["select area label", "port make", "select clear"]
    return "\n".join([*out, "save ldo", "gds write ldo.gds", "quit -noprompt", ""])


def _magic(tcl: str, d: Path, runner=None) -> None:
    (d / "s.tcl").write_text(tcl)
    if runner is not None:  # sandboxed: the image's Magic, d mounted at /work
        out = runner.run(
            ["ll", "magic", "-dnull", "-noconsole", "-rcfile", MAGICRC, "/work/s.tcl"],
            d, 1800, "magic.log",
        )  # fmt: skip
        if out.timed_out or out.exit_code != 0:
            raise RuntimeError(f"magic exited {out.exit_code} (timed_out={out.timed_out})")
        return
    subprocess.run(
        ["magic", "-dnull", "-noconsole", "-rcfile", MAGICRC, str(d / "s.tcl")],
        check=True, capture_output=True, timeout=1800, cwd=d,
    )  # fmt: skip


def main(outdir: str, runner=None) -> int:
    if runner is None and shutil.which("magic") is None:
        print("magic not found", file=sys.stderr)
        return 2
    d = Path(outdir)
    d.mkdir(parents=True, exist_ok=True)
    devs = parse_devices((HERE / "ldo.spice").read_text(), "ldo")
    tcl, cells = pass1_tcl(devs)
    _magic(tcl, d, runner)
    cal = (d / "wl_cal.mag").read_text()
    mags = {p.stem: p.read_text() for p in d.glob("wl_dev_*_f.mag")}
    _magic(fix_tcl(cells, mags, cal), d, runner)
    mags = {p.stem: p.read_text() for p in d.glob("wl_dev_*_f.mag")}
    insts, rects, obstacles = plan(devs, cells, mags, cal)
    if bad := conflicts(rects, obstacles):
        print("\n".join(bad[:20]), file=sys.stderr)
        return 1
    _magic(pass2_tcl(insts, rects), d, runner)
    print(d / "ldo.gds")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "ldo_layout"))
