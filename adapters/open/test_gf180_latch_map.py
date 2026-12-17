"""Gate-level check of latch_maps/gf180.v: each mapped `$_DLATCH_*_` primitive goes through the synth script that 
`OpenBackend.synthesize` generates, and the netlist is simulated against the foundry cells.

Skips unless yosys, iverilog and the gf180 PDK are present (they are not in plain CI). Set WL_PDK_ROOT for a PDK outside 
the image; set WL_YOSYS to use another yosys binary.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from adapters.open.backend import LATCH_MAP_DIR
from adapters.open.pdk import PDK_ROOT, get_pdk
from adapters.open.test_p1_backend import _synth_lines

ROOT = os.environ.get("WL_PDK_ROOT", PDK_ROOT)
SCL = Path(ROOT) / "gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu7t5v0"
YOSYS = shutil.which(os.environ.get("WL_YOSYS", "yosys"))
VARIANTS = re.findall(
    r"^module \\\$_DLATCH_(\w+)_ ", (LATCH_MAP_DIR / get_pdk("gf180").latch_map).read_text(), re.M
)

pytestmark = pytest.mark.skipif(
    not (YOSYS and shutil.which("iverilog") and SCL.is_dir()),
    reason="needs yosys, iverilog and the gf180 PDK",
)


def _bench(kind: str) -> tuple[str, str]:
    """(one-primitive netlist, testbench). `kind`: enable, then reset polarity and value."""
    enable = "e" if kind[0] == "P" else "!e"
    body = f"if ({enable}) q = d;"
    ins, pins = ["e", "d"], ".E(e), .D(d), .Q(q)"
    if len(kind) == 3:
        reset = "r" if kind[1] == "P" else "!r"
        body = f"if ({reset}) q = 1'b{kind[2]}; else {body}"
        ins, pins = [*ins, "r"], f"{pins}, .R(r)"
    ports = ", ".join(f"input {i}" for i in ins)
    dut = f"module t({ports}, output q);\n  \\$_DLATCH_{kind}_ u ({pins});\nendmodule\n"
    conn = ", ".join(f".{i}({i})" for i in ins)
    flips = "".join(f"      if (k == {n}) {i} = {i} !== 1'b1;\n" for n, i in enumerate(ins))
    # One input changes at a time, so no comparison depends on the order of simultaneous edges.
    tb = f"""module gold({ports}, output reg q);
  always @* begin {body} end
endmodule
module tb;
  reg {", ".join(ins)};
  wire a, b;
  integer n, k, cmp = 0, err = 0;
  gold g({conn}, .q(a));
  t u({conn}, .q(b));
  initial begin
    for (n = 0; n < 5000; n = n + 1) begin
      k = $urandom % {len(ins)};
{flips}      #20;
      if (a !== 1'bx) begin cmp = cmp + 1; if (a !== b) err = err + 1; end
    end
    $display("%0d %0d", cmp, err);
  end
endmodule
"""
    return dut, tb


@pytest.mark.parametrize("kind", VARIANTS)
def test_gf180_mapped_latch_matches_primitive(tmp_path, kind):
    dut, tb = _bench(kind)
    rtl = tmp_path / "t.v"
    rtl.write_text(dut)
    job, lines = _synth_lines(tmp_path, str(rtl), "gf180")
    script = "\n".join(lines).replace("/work/", f"{job}/").replace(PDK_ROOT, ROOT)
    # -icells: the input netlist instantiates the internal latch primitive directly.
    script = script.replace("read_verilog ", "read_verilog -icells ", 1)
    (job / "host.ys").write_text(script + "\n")
    (job / "t.synth.v").unlink()  # the fake runner's placeholder
    subprocess.run([YOSYS, "-q", "-s", str(job / "host.ys")], check=True, cwd=job, timeout=120)

    netlist = job / "t.synth.v"
    text = netlist.read_text()
    cell = {"0": "latrnq_1", "1": "latsnq_1"}[kind[2]] if len(kind) == 3 else "latq_1"
    assert f"gf180mcu_fd_sc_mcu7t5v0__{cell}" in text
    assert "DLATCH_" not in text.replace("_TECHMAP_DLATCH_", "")

    bench = tmp_path / "tb.v"
    bench.write_text(tb)
    models = [SCL / "verilog/primitives.v", SCL / "verilog/gf180mcu_fd_sc_mcu7t5v0.v"]
    sim = tmp_path / "sim"
    subprocess.run(
        ["iverilog", "-g2012", "-DFUNCTIONAL", "-s", "tb", "-o", sim, bench, netlist, *models],
        check=True,
        timeout=60,
    )
    out = subprocess.run(
        ["vvp", sim], check=True, capture_output=True, text=True, timeout=60
    ).stdout.split()
    compared, errors = int(out[-2]), int(out[-1])
    assert compared > 0 and errors == 0, f"{errors}/{compared} mismatches"
