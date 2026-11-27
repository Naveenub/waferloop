import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SUITE = yaml.safe_load((ROOT / "eval/suites/rtl_to_gds_smoke.yaml").read_text())
IBEX = next(b for b in SUITE["blocks"] if b["name"] == "ibex")
D = ROOT / "tools/flows/ibex"


def test_ibex_config_matches_suite():
    cfg = yaml.safe_load((D / "config.yaml").read_text())
    assert cfg["USE_SLANG"] is True and cfg["DESIGN_NAME"] == IBEX["top"]
    files = [f.removeprefix("dir::") for f in cfg["VERILOG_FILES"]]
    assert files == [f"src/{f}" for f in IBEX["files"]] + ["prim_buf.sv"]
    assert [f.removeprefix("dir::") for f in cfg["VERILOG_INCLUDE_DIRS"]] == [
        f"src/{i}" for i in IBEX["include_dirs"]
    ]


def test_ibex_source_env_matches_suite_rev():
    env = (D / "source.env").read_text()
    assert re.search(rf"^REV={IBEX['rev']}$", env, re.M)
    assert f"https://github.com/{IBEX['source'].removeprefix('git:')}" in env


def test_prim_buf_shim_wraps_generic():
    sv = (D / "prim_buf.sv").read_text()
    assert "module prim_buf" in sv and "prim_generic_buf" in sv
    assert "vendor/lowrisc_ip/ip/prim_generic/rtl/prim_generic_buf.sv" in IBEX["files"]
