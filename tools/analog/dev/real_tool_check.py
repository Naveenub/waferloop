"""Dev check of AnalogBackend drc/lvs/xschem against REAL Magic/Netgen/Xschem on the host.

Needs a Magic that loads the sky130A tech (apt's 8.3.105 segfaults, so it is refused below), netgen, xschem
and the pinned PDK at /opt/pdk. The image pins Magic 8.3.623 (MAGIC_VERSION in images/tools.lock.env); host runs
so far used 8.3.709, so 8.3.623 is checked by the image build's smoke (images/magic-smoke.tcl), not by this script. Runs tools on the host with /work mapped: repo-owned input only.
Run: PYTHONPATH=.:services/analog python tools/analog/dev/real_tool_check.py
"""

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from adapters.open.analog import AnalogBackend
from adapters.open.runner import RunOutcome

MAGICRC = "/opt/pdk/sky130A/libs.tech/magic/sky130A.magicrc"
GEN = """load TOP -quiet
box 0 0 0 0
magic::gencell sky130::sky130_fd_pr__nfet_01v8 inst0 w 1.0 l 0.15 nf 1 \\
  diffcov 100 polycov 100 guard 1 compatible 0
select top cell
save TOP
gds write {gds}
quit -noprompt
"""
EXT = """gds read {gds}
load TOP
extract do local
extract all
ext2spice lvs
ext2spice -o {out}

quit -noprompt
"""


class HostRunner:
    def run(self, argv, workdir, timeout_s, log_name):
        shutil.rmtree("/work", ignore_errors=True)
        shutil.copytree(workdir, "/work")
        with open(f"/work/{log_name}", "wb") as f:
            p = subprocess.run(
                argv, cwd="/work", stdout=f, stderr=subprocess.STDOUT, timeout=timeout_s
            )
        shutil.copytree("/work", workdir, dirs_exist_ok=True)
        return RunOutcome(p.returncode)


def magic(tcl: str, d: Path) -> None:
    (d / "s.tcl").write_text(tcl)
    subprocess.run(
        ["magic", "-dnull", "-noconsole", "-rcfile", MAGICRC, str(d / "s.tcl")],
        check=True, capture_output=True, timeout=120, cwd=d,
    )  # fmt: skip


def magic_version() -> tuple[int, ...]:
    out = subprocess.run(["magic", "--version"], capture_output=True, text=True, timeout=30).stdout
    m = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", out)
    return tuple(int(x) for x in m.groups()) if m else ()


def main() -> int:
    v = magic_version()
    if not v or v < (8, 3, 600):
        print(
            f"magic {'.'.join(map(str, v)) or 'not found'} cannot be used: apt's 8.3.105 segfaults on sky130A",
            file=sys.stderr,
        )
        return 2
    d = Path(tempfile.mkdtemp())
    gds, ext = d / "top.gds", d / "ext.spice"
    magic(GEN.format(gds=gds), d)
    (d / "TOP.mag").unlink()  # extract from the GDS, not the saved .mag
    for m in d.glob("*.mag"):
        m.unlink()
    magic(EXT.format(gds=gds, out=ext), d)
    bad = d / "bad.spice"
    bad.write_text(ext.read_text().replace(" w=1 l=0.15", " w=2 l=0.15"))
    (d / "junk.gds").write_text("junk")
    b = AnalogBackend(HostRunner(), d / "jobs")
    got = {
        "drc_real_layout": b.drc(str(gds), {"top": "TOP"}).status,
        "drc_junk_gds": b.drc(str(d / "junk.gds"), {"top": "TOP"}).status,
        "lvs_match": b.lvs(str(gds), str(ext), {"top": "TOP"}).status,
        "lvs_wrong_w": b.lvs(str(gds), str(bad), {"top": "TOP"}).status,
    }
    print(got)
    want = {
        "drc_real_layout": "fail",
        "drc_junk_gds": "error",
        "lvs_match": "ok",
        "lvs_wrong_w": "fail",
    }
    return 0 if got == want else 1


if __name__ == "__main__":
    sys.exit(main())
