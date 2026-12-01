"""ldo.sch must stay in step with ldo.spice (the netlist the gate simulates)."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from analog_flow.hints import parse_devices

ROOT = Path(__file__).resolve().parents[3]
LDO = ROOT / "tools/analog/ldo"
sys.path.insert(0, str(LDO))
PDK = Path("/opt/pdk/sky130A/libs.tech/xschem/xschemrc")
needs_xschem = pytest.mark.skipif(
    shutil.which("xschem") is None or not PDK.is_file(), reason="xschem/PDK not available"
)


def norm(netlist: str, subckt: str) -> tuple[set[str], dict]:
    text = re.sub(r"expr\('[^']*'\)", "0", netlist)
    text = re.sub(r"^\*\*(\.(?:subckt|ends))", r"\1", text, flags=re.M)  # xschem's header
    ports: set[str] = set()
    for ln in text.splitlines():
        s = ln.lstrip("*")  # xschem writes the header as `**.subckt` in its plain netlist
        if s.lower().startswith(".subckt " + subckt):
            ports = set(s.split()[2:])
    devs = {}
    for d in parse_devices(text, subckt):
        p = {k: v for k, v in d.params if k in ("w", "l", "nf", "m", "mult")}
        if d.kind == "res":
            p.pop("w", None)  # the resistor symbol bakes W into the model name (0p69)
        m = max(p.get("m", 1), p.get("mult", 1))
        nets = tuple(d.nets) if d.kind == "mos" else (frozenset(d.nets[:2]), d.nets[2])
        devs[d.name.upper()] = (d.model, nets, p.get("w"), p.get("l"), p.get("nf"), m)
    return ports, devs


def test_committed_sch_matches_generator():
    import gen_sch

    assert (LDO / "ldo.sch").read_text() == gen_sch.build()


def test_wires_connect_exactly_the_netlist_nets():
    """No Xschem needed: wire/pin/label geometry alone reproduces ldo.spice's connectivity."""
    import gen_sch

    assert gen_sch.geometry_errors() == []


def test_a_wiring_slip_is_caught(monkeypatch):
    import gen_sch

    # tie the vg wire into d1 and the geometry check must object
    monkeypatch.setattr(gen_sch, "WIRES", [*gen_sch.WIRES, [(320, -20), (260, -40)]])
    assert gen_sch.geometry_errors()


@needs_xschem
def test_xschem_netlist_equals_ldo_spice(tmp_path):
    subprocess.run(
        ["xschem", "-n", "-s", "-q", "--no_x", "--preinit", "set PDK_ROOT /opt/pdk",
         "--rcfile", str(PDK), "-o", str(tmp_path), "--netlist_filename", "top.spice",
         str(LDO / "ldo.sch")],
        check=True, capture_output=True, timeout=120,
    )  # fmt: skip
    got_ports, got = norm((tmp_path / "top.spice").read_text(), "ldo")
    want_ports, want = norm((LDO / "ldo.spice").read_text(), "ldo")
    assert got_ports == want_ports
    assert got == want
