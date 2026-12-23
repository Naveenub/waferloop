"""Runs the verify stages against the REAL tools when they are on PATH (skipped otherwise).

No docker: a local runner maps /work to the job dir. It exists to catch drift between the parsers /
generated scripts and what sby, Verilator and Netgen actually print, which fakes cannot.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from adapters.open.backend import OpenBackend
from adapters.open.runner import RunOutcome

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "eval/p2_cases"
need = pytest.mark.skipif(
    not all(shutil.which(t) for t in ("sby", "yosys", "z3", "verilator", "g++", "make"))
    or not os.access("/", os.W_OK),
    reason="needs sby, yosys, z3, verilator, g++, make and a writable / (for the /work link)",
)


class LocalRunner:
    def run(self, argv, workdir, timeout_s, log_name):
        if os.path.lexists("/work"):
            os.remove("/work")
        os.symlink(workdir, "/work")
        with open(workdir / log_name, "w") as f:
            try:
                p = subprocess.run(
                    list(argv), cwd=workdir, stdout=f, stderr=subprocess.STDOUT, timeout=timeout_s
                )
            except subprocess.TimeoutExpired:
                return RunOutcome(124, True)
        return RunOutcome(p.returncode, False)


@pytest.fixture
def be(tmp_path):
    return OpenBackend(LocalRunner(), tmp_path / "w")


def _formal(be, rtl, props, top, engine):
    return be.formal(
        [str(CASES / rtl)], str(CASES / props), {"top": top, "engine": engine, "depth": 20}
    )


@need
@pytest.mark.parametrize("engine", ["smtbmc_z3", "abc_pdr"])
@pytest.mark.parametrize(
    "rtl,props,top,verdict",
    [
        ("formal/counter_good.v", "formal/props_le9.v", "counter_formal", "ok"),
        ("formal/counter_bug.v", "formal/props_le9.v", "counter_formal", "fail"),
        ("coverage/fifo4.v", "formal/props_fifo4.v", "fifo4_formal", "ok"),
        ("formal/fifo4_bug.v", "formal/props_fifo4.v", "fifo4_formal", "fail"),
        ("coverage/arb4.v", "formal/props_arb4.v", "arb4_formal", "ok"),
        ("formal/arb4_bug.v", "formal/props_arb4.v", "arb4_formal", "fail"),
        ("coverage/gray4.v", "formal/props_gray4.v", "gray4_formal", "ok"),
        ("formal/gray4_bug.v", "formal/props_gray4.v", "gray4_formal", "fail"),
        ("coverage/lfsr8.v", "formal/props_lfsr8.v", "lfsr8_formal", "ok"),
        ("coverage/fifo16.v", "formal/props_fifo16.v", "fifo16_formal", "ok"),
        ("formal/fifo16_bug.v", "formal/props_fifo16.v", "fifo16_formal", "fail"),
        ("coverage/spi_master.v", "formal/props_spi.v", "spi_formal", "ok"),
        ("formal/spi_master_bug.v", "formal/props_spi.v", "spi_formal", "fail"),
        ("coverage/axil_regs.v", "formal/props_axil.v", "axil_formal", "ok"),
        ("formal/axil_regs_bug.v", "formal/props_axil.v", "axil_formal", "fail"),
    ],
)
def test_real_sby_verdicts(be, rtl, props, top, verdict, engine):
    r = _formal(be, rtl, props, top, engine)
    assert r.status == verdict, r.violations
    if verdict == "fail":
        assert r.violations[0]["kind"] == "formal_cex" and r.metrics["cex_step"] >= 1
    else:
        assert r.metrics["proof_complete"] == 1.0


@need
def test_real_sby_induction_failure_is_inconclusive_not_a_counterexample(be):
    # props_ne12 is true but not 2-inductive: smtbmc must say unknown, not a counterexample.
    r = be.formal(
        [str(CASES / "formal/counter_good.v")],
        str(CASES / "formal/props_ne12.v"),
        {"top": "counter_formal", "engine": "smtbmc_z3", "depth": 2},
    )
    kinds = {v["kind"] for v in r.violations}
    assert r.status == "fail" and kinds == {"formal_inconclusive"}


@need
@pytest.mark.parametrize(
    "top",
    [
        "alu_small",
        "fifo4",
        "arb4",
        "crc8",
        "gray4",
        "lfsr8",
        "pwm8",
        "uart_core",
        "fifo16",
        "spi_master",
        "axil_regs",
    ],
)
def test_real_verilator_coverage(be, top):
    r = be.simulate(
        [str(CASES / f"coverage/{top}.v")], str(CASES / f"coverage/{top}_tb.sv"), {"top": top}
    )
    assert r.status == "ok", r.violations
    assert 0 < r.metrics["coverage_pct"] < 100  # seeds leave holes
    assert any(v["kind"] == "coverage_hole" for v in r.violations)
