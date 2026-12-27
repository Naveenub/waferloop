"""Real-image check of the P2 signoff stages: `make image-signoff-smoke`.

The unit tests feed canned Magic/Netgen/OpenSTA text to the parsers; this runs the real tools in the pinned image (through
the sandboxed DockerRunner, same as the flow) and asserts what canned text cannot:

  drc  a clean 1um x 1um met1 square reports COUNT 0; a sub-minimum-width one reports >= 1 itemized
       is in microns (a wrong unit scale is off by orders of magnitude).
  lvs  Magic extraction of the smoke layout gives a netlist, Netgen matches it to itself and
  does NOT
       match a copy with a changed device width (a negative control, so the parser cannot call real
       output clean by default).
  sta  OpenROAD builds a placed odb from a two-flop netlist; `OpenBackend.sta` reads real
  report_wns /
       report_worst_slack output at 10 ns (setup met, every figure present) and at 0.05 ns (wns
       < 0).

The scripts are the backend's own (`adapters/open/signoff_scripts.py`), not copies. NOT covered: the Verilog-netlist LVS
path (`OpenBackend.lvs`) on a routed block; `make eval-p2` still decides that.

Exit 0 = every check passed, 1 = a check failed (see the json), 2 = image not built / docker missing.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from adapters.open.backend import OpenBackend
from adapters.open.common import CORNER_LIBS, SKY130_LIB_DIR
from adapters.open.parsers import parse_netgen_lvs, parse_netgen_lvs_report
from adapters.open.runner import DEFAULT_IMAGE, DockerRunner
from adapters.open.signoff import CELL_SPICE, MAGICRC, NETGEN_SETUP
from adapters.open.signoff_scripts import extract_tcl

PDK_LIBS = "/opt/pdk/sky130A/libs.ref/sky130_fd_sc_hd"
TLEF = f"{PDK_LIBS}/techlef/sky130_fd_sc_hd__nom.tlef"
CELL_LEF = f"{PDK_LIBS}/lef/sky130_fd_sc_hd.lef"

GEN_TCL = """crashbackups disable
load GOOD -quiet
box 0um 0um 1um 1um
paint metal1
save GOOD
gds write /work/good.gds
load BAD -quiet
box 0um 0um 0.05um 1um
paint metal1
save BAD
gds write /work/bad.gds
load TOP -quiet
box 0 0 0 0
magic::gencell sky130::sky130_fd_pr__nfet_01v8 inst0 w 1.0 l 0.15 nf 1 diffcov 100 polycov 100 \\
    guard 1 compatible 0
select top cell
save TOP
gds write /work/top.gds
puts WL_GEN_OK
quit -noprompt
"""

TOP_V = """module top(input clk, input d, output q);
  wire a, b;
  sky130_fd_sc_hd__dfxtp_1 r1 (.CLK(clk), .D(d), .Q(a));
  sky130_fd_sc_hd__inv_1 u (.A(a), .Y(b));
  sky130_fd_sc_hd__dfxtp_1 r2 (.CLK(clk), .D(b), .Q(q));
endmodule
"""

BUILD_ODB = f"""read_lef {TLEF}
read_lef {CELL_LEF}
read_liberty {SKY130_LIB_DIR}/{CORNER_LIBS["tt"]}
read_verilog /work/top.v
link_design top
initialize_floorplan -die_area "0 0 40 40" -core_area "2.72 2.72 37.12 37.12" -site unithd
global_placement -skip_io
write_db /work/top.odb
exit
"""

_W = re.compile(r"\b([wW])=([0-9][0-9.eE+-]*)")


def mutate_spice(text: str) -> str | None:
    """Extracted netlist with the first device width doubled; None if it has no width."""
    m = _W.search(text)
    if not m:
        return None
    new = f"{m[1]}={float(m[2]) * 2:g}"
    return text[: m.start()] + new + text[m.end() :]


def box_scale_ok(violations: list[dict]) -> bool:
    """Boxes of a 1 um-scale layout must be micron-sized (0.04..5); a wrong scale is off >10x."""
    if not violations:
        return False
    spans = [
        max(abs(v["bbox"]["x2"] - v["bbox"]["x1"]), abs(v["bbox"]["y2"] - v["bbox"]["y1"]))
        for v in violations
        if "bbox" in v
    ]
    return bool(spans) and all(0.04 <= s <= 5 for s in spans)


class Check:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, name: str, ok: bool, detail: str = "") -> bool:
        self.rows.append({"check": name, "ok": bool(ok), "detail": detail[:600]})
        return bool(ok)

    @property
    def passed(self) -> bool:
        return bool(self.rows) and all(r["ok"] for r in self.rows)


def _tail(path: Path, n: int = 12) -> str:
    return (
        "\n".join(path.read_text(errors="replace").splitlines()[-n:])
        if path.is_file()
        else "(no log)"
    )


def run(runner, work: Path) -> Check:
    chk = Check()
    work.mkdir(parents=True, exist_ok=True)
    (work / "gen.tcl").write_text(GEN_TCL)
    runner.run(
        ["magic", "-dnull", "-noconsole", "-rcfile", MAGICRC, "/work/gen.tcl"], work, 300, "gen.log"
    )
    gen_ok = chk.add(
        "gen_layouts",
        "WL_GEN_OK" in (work / "gen.log").read_text(errors="replace"),
        _tail(work / "gen.log"),
    )
    be = OpenBackend(runner, work / "jobs")
    if gen_ok:
        good = be.drc(str(work / "good.gds"), {"top": "GOOD"})
        chk.add(
            "drc_clean_layout_is_clean",
            good.status == "ok" and good.metrics.get("drc_count") == 0,
            f"{good.status} {good.metrics} {good.violations[:2]}",
        )
        bad = be.drc(str(work / "bad.gds"), {"top": "BAD"})
        chk.add(
            "drc_violation_is_itemized",
            bad.status == "fail" and bad.metrics.get("drc_count", 0) >= 1 and bool(bad.violations),
            f"{bad.status} {bad.metrics} {bad.violations[:2]}",
        )
        chk.add(
            "drc_box_units_are_microns",
            box_scale_ok(bad.violations),
            str([v.get("bbox") for v in bad.violations[:3]]),
        )
        # extraction with the backend's own script, then netgen spice-vs-spice: self match + changed-width control
        (work / "extract.tcl").write_text(
            extract_tcl(
                gds="/work/top.gds", top="TOP", cell_spice=CELL_SPICE, out_spice="/work/TOP.spice"
            )
        )
        runner.run(
            ["magic", "-dnull", "-noconsole", "-rcfile", MAGICRC, "/work/extract.tcl"],
            work,
            300,
            "extract.log",
        )
        spice = work / "TOP.spice"
        if chk.add(
            "extract_writes_netlist",
            spice.is_file() and spice.stat().st_size > 0,
            _tail(work / "extract.log"),
        ):
            mut = mutate_spice(spice.read_text())
            if chk.add(
                "mutant_netlist_built", mut is not None, "no w= found in the extracted netlist"
            ):
                (work / "mut.spice").write_text(mut)
                # netgen refuses to compare a file with itself ("Both cells are in the same
                # netlist") and writes no report, so the self match reads a copy
                shutil.copyfile(spice, work / "ref.spice")
                for name, other in (("self", "ref.spice"), ("mutant", "mut.spice")):
                    runner.run(
                        [
                            "netgen",
                            "-batch",
                            "lvs",
                            "/work/TOP.spice TOP",
                            f"/work/{other} TOP",
                            NETGEN_SETUP,
                            f"/work/lvs_{name}.rpt",
                        ],
                        work,
                        300,
                        f"netgen_{name}.log",
                    )
                rs = (
                    (work / "lvs_self.rpt").read_text(errors="replace")
                    if (work / "lvs_self.rpt").is_file()
                    else ""
                )
                rm = (
                    (work / "lvs_mutant.rpt").read_text(errors="replace")
                    if (work / "lvs_mutant.rpt").is_file()
                    else ""
                )
                chk.add(
                    "lvs_self_match_is_clean",
                    parse_netgen_lvs(rs),
                    rs[-400:] or _tail(work / "netgen_self.log"),
                )
                chk.add(
                    "lvs_changed_width_is_not_clean",
                    bool(rm) and not parse_netgen_lvs(rm) and bool(parse_netgen_lvs_report(rm)),
                    rm[-400:] or _tail(work / "netgen_mutant.log"),
                )
    # STA
    (work / "top.v").write_text(TOP_V)
    (work / "build.tcl").write_text(BUILD_ODB)
    runner.run(["openroad", "-no_splash", "-exit", "/work/build.tcl"], work, 600, "build.log")
    odb = work / "top.odb"
    if chk.add("odb_built", odb.is_file() and odb.stat().st_size > 0, _tail(work / "build.log")):
        met = be.sta(str(odb), {"clock_port": "clk", "clock_period_ns": 10})
        chk.add(
            "sta_met_at_10ns",
            met.status == "ok" and {"wns_ns", "setup_ws_ns", "hold_ws_ns"} <= met.metrics.keys(),
            f"{met.status} {met.metrics} {met.violations[:2]}",
        )
        tight = be.sta(str(odb), {"clock_port": "clk", "clock_period_ns": 0.05})
        chk.add(
            "sta_violated_at_0p05ns",
            tight.status == "fail" and tight.metrics.get("wns_ns", 0) < 0,
            f"{tight.status} {tight.metrics} {tight.violations[:2]}",
        )
    return chk


def main(argv: list[str]) -> int:
    out_path = Path(argv[0] if argv else "signoff_smoke.json")
    if shutil.which("docker") is None:
        print("docker not found", file=sys.stderr)
        return 2
    image = DockerRunner().image
    if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode != 0:
        print(f"image {image} not built (run `make image`)", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="wl-signoff-smoke-") as d:
        chk = run(DockerRunner(), Path(d))
    out_path.write_text(
        json.dumps(
            {"image": image or DEFAULT_IMAGE, "passed": chk.passed, "checks": chk.rows}, indent=2
        )
    )
    for r in chk.rows:
        print(
            ("PASS " if r["ok"] else "FAIL ")
            + r["check"]
            + ("" if r["ok"] else f"\n    {r['detail']}")
        )
    return 0 if chk.passed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
