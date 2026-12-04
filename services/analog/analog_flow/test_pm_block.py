"""The pm_deg block of tools/analog/ldo/tb_ldo.cir.tmpl against loops with a known phase margin.

ngspice's control language reads `<`/`>` inside `let` as redirects and has no `sgn`/`sum`, so the block is plain
arithmetic; this runs it on a 3-pole loop whose margin is known in closed form. Skips without ngspice.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

TMPL = Path(__file__).resolve().parents[3] / "tools/analog/ldo/tb_ldo.cir.tmpl"
pytestmark = pytest.mark.skipif(shutil.which("ngspice") is None, reason="needs ngspice")


def _block() -> str:
    s = TMPL.read_text()
    return s[s.index("let vfbn") : s.index("echo WL_MEAS_@NONCE@ pm_deg")].replace("xu.vfb", "vfb")


def _ref(k: float) -> float:
    f = np.logspace(0, 7, 200000)
    t = k / (1 + 1j * f / (1 / (2 * np.pi * 1e3 * 1.59e-6))) ** 3
    g = 20 * np.log10(abs(t))
    if g[0] < 0:
        return -180.0
    return 180 + float(np.degrees(np.unwrap(np.angle(t)))[np.argmax(g < 0)])


@pytest.mark.parametrize("k", [0.5, 2, 5, 30, 200])
def test_pm_block_matches_closed_form(tmp_path, k):
    deck = f"""* 3-pole loop
VREF vref 0 0 ac 1
E1 x 0 vref vfb {k}
R1 x a 1k
C1 a 0 1.59u
E2 b 0 a 0 1
R2 b c 1k
C2 c 0 1.59u
E3 d 0 c 0 1
R3 d vfb 1k
C3 vfb 0 1.59u
.control
ac dec 20 1 1e7
{_block()}echo PM $&pm_deg
.endc
.end
"""
    (tmp_path / "d.cir").write_text(deck)
    out = subprocess.run(["ngspice", "-b", "d.cir"], cwd=tmp_path, capture_output=True, text=True).stdout
    got = float(re.search(r"^PM (\S+)", out, re.M).group(1))
    assert got == pytest.approx(_ref(k), abs=0.5)
