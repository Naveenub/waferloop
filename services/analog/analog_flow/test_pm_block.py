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


def _ref(k: float, n: int = 3) -> float:
    f = np.logspace(0, 7, 200000)
    t = k / (1 + 1j * f / (1 / (2 * np.pi * 1e3 * 1.59e-6))) ** n
    g = 20 * np.log10(abs(t))
    if g[0] < 0:
        return -180.0
    pm = 180 + float(np.degrees(np.unwrap(np.angle(t)))[np.argmax(g < 0)])
    return max(pm, -180.0)  # 360 deg or more of lag is reported as the fail-closed -180


def _deck(k: float, n: int) -> str:
    """n cascaded 1 kohm / 1.59 uF poles (buffered) after a gain of k; the last pole node is vfb."""
    lines = ["* n-pole loop", "VREF vref 0 0 ac 1", f"E1 x 0 vref vfb {k}"]
    prev = "x"
    for i in range(1, n + 1):
        node = "vfb" if i == n else f"a{i}"
        lines += [f"R{i} {prev} {node} 1k", f"C{i} {node} 0 1.59u"]
        if i < n:
            lines.append(f"E{i + 10} b{i} 0 {node} 0 1")
            prev = f"b{i}"
    return "\n".join(lines)


def _pm(tmp_path, k: float, n: int) -> float:
    deck = f"""{_deck(k, n)}
.control
ac dec 20 1 1e7
{_block()}echo PM $&pm_deg
.endc
.end
"""
    (tmp_path / "d.cir").write_text(deck)
    out = subprocess.run(
        ["ngspice", "-b", "d.cir"], cwd=tmp_path, capture_output=True, text=True
    ).stdout
    return float(re.search(r"^PM (\S+)", out, re.M).group(1))


@pytest.mark.parametrize("k", [0.5, 2, 5, 30, 200])
def test_pm_block_matches_closed_form(tmp_path, k):
    assert _pm(tmp_path, k, 3) == pytest.approx(_ref(k, 3), abs=0.5)


@pytest.mark.parametrize("n,k", [(2, 30), (4, 5), (4, 200), (5, 5), (5, 200)])
def test_pm_block_matches_closed_form_more_poles(tmp_path, n, k):
    assert _pm(tmp_path, k, n) == pytest.approx(_ref(k, n), abs=0.5)


@pytest.mark.parametrize("n,k", [(5, 1000), (5, 5000), (6, 1000)])
def test_pm_block_fails_closed_on_360_deg_of_lag(tmp_path, n, k):
    """True margin below -180 deg used to alias back to a large positive number and pass the 40 deg limit."""
    assert _ref(k, n) == -180.0
    assert _pm(tmp_path, k, n) == pytest.approx(-180.0, abs=0.5)
