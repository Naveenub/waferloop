"""Scripted LDO layout: plan checked without Magic; DRC/LVS only where the tools exist."""

import shutil
import sys
from pathlib import Path

import pytest

from analog_flow.hints import parse_devices

ROOT = Path(__file__).resolve().parents[3]
LDO = ROOT / "tools/analog/ldo"
sys.path.insert(0, str(LDO))
sys.path.insert(0, str(ROOT / "tools/analog/dev"))
import gen_layout as gl  # noqa: E402

DEVS = parse_devices((LDO / "ldo.spice").read_text(), "ldo")
CAL = "<< metal1 >>\nrect 0 0 10 10\n"  # 1 um = 10 file units
PINS = {"mos": "D0 G0 S0 B", "res": "P M B"}


def fake_mag(kind: str, bad: str | None = None) -> str:
    names = [bad or n for n in PINS[kind].split()]
    rows = [
        f"rlabel metal1 {10 + 20 * i - 2} 18 {10 + 20 * i + 2} 22 0 {n}"
        for i, n in enumerate(names)
    ]
    return "\n".join(["<< metal1 >>", "rect 0 0 90 40", *rows, ""])


def build(bad: str | None = None):
    _, cells = gl.pass1_tcl(DEVS)
    kinds = {cells[gl.cell_key(d)] + "_f": d.kind for d in DEVS}
    mags = {c: fake_mag(k, bad) for c, k in kinds.items()}
    return gl.plan(DEVS, cells, mags, CAL)


def test_pass1_makes_one_cell_per_geometry_with_per_finger_w():
    tcl, cells = gl.pass1_tcl(DEVS)
    assert len(cells) == len({gl.cell_key(d) for d in DEVS})
    assert "magic::gencell sky130::sky130_fd_pr__nfet_01v8 inst0 w 2 l 1 nf 16" in tcl  # XM5: 32/16
    assert "sky130_fd_pr__res_xhigh_po_0p69 inst0 w 0.69 l 23" in tcl
    assert tcl.count("flatten") == len(cells)


def test_plan_places_every_instance_and_routes_every_net():
    insts, routes, obstacles = build()
    assert len(insts) == 6 + 60 + 4  # XM1-6, XMP m=60, XR1/2A/2B/2C
    assert len({x for _, x, _ in insts}) == len(insts)
    nets = {r.net for r in routes if r.layer == "metal3"}
    assert nets == {"vin", "vout", "vref", "ibias", "vss", "d1", "vg", "tail", "vfb", "nr1", "nr2"}
    assert gl.conflicts(routes, obstacles) == []


def test_two_nets_on_one_riser_column_are_caught():
    pins = [gl.Rect("pin", "a", 5, 1, 5, 1), gl.Rect("pin", "b", 5, 2, 5, 2)]
    assert gl.conflicts(gl.route(pins), [])

def test_unknown_pin_label_stops_the_build():
    with pytest.raises(ValueError, match="not a known pin"):
        build(bad="X9")


def test_pass2_paints_ports_and_writes_gds():
    insts, routes, _ = build()
    tcl = gl.pass2_tcl(insts, routes)
    assert tcl.count("getcell") == len(insts)
    assert tcl.count("port make") == 5 and "label vout c metal3" in tcl
    assert tcl.rstrip().endswith("quit -noprompt") and "gds write ldo.gds" in tcl


PDK = Path("/opt/pdk/sky130A/libs.tech/magic/sky130A.magicrc")


@pytest.mark.skipif(
    not (shutil.which("magic") and shutil.which("netgen") and PDK.is_file()),
    reason="magic/netgen/PDK not available",
)
def test_ldo_layout_is_drc_and_lvs_clean(tmp_path):
    from real_tool_check import HostRunner

    from adapters.open.analog import AnalogBackend

    assert gl.main(str(tmp_path)) == 0
    b, gds = AnalogBackend(HostRunner(), tmp_path / "jobs"), str(tmp_path / "ldo.gds")
    assert b.drc(gds, {"top": "ldo"}).status == "ok"
    assert b.lvs(gds, str(LDO / "ldo.spice"), {"top": "ldo"}).status == "ok"
