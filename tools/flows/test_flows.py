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


SIMPLE = ["uart_tx", "fifo_sync", "alu32"]


def _block(name):
    return next(b for b in SUITE["blocks"] if b["name"] == name)


def test_simple_flow_configs_match_suite():
    for name in SIMPLE:
        b, d = _block(name), ROOT / f"tools/flows/{name}"
        assert b["flow_config"] == f"tools/flows/{name}/config.yaml"
        cfg = yaml.safe_load((d / "config.yaml").read_text())
        assert cfg["DESIGN_NAME"] == b["top"]
        assert [f.removeprefix("dir::") for f in cfg["VERILOG_FILES"]] == [
            f"src/{f}" for f in b["files"]
        ]
        incl = [i.removeprefix("dir::") for i in cfg.get("VERILOG_INCLUDE_DIRS", [])]
        assert incl == [f"src/{i}" for i in b.get("include_dirs", [])]


def test_simple_flow_sources_match_suite_rev():
    for name in SIMPLE:
        b = _block(name)
        env = (ROOT / f"tools/flows/{name}/source.env").read_text()
        assert re.search(rf"^REV={b['rev']}$", env, re.M)
        assert f"https://github.com/{b['source'].removeprefix('git:')}" in env


def test_alu32_is_combinational():
    cfg = yaml.safe_load((ROOT / "tools/flows/alu32/config.yaml").read_text())
    assert cfg["CLOCK_PORT"] is None


def test_makefile_image_uses_lock_pins():
    mk = (ROOT / "Makefile").read_text()
    assert "include images/tools.lock.env" in mk and "$(IMAGE_TAG)" in mk
    assert "image-digest:" in mk
    for arg in (
        "NIX_VERSION",
        "LIBRELANE_TAG",
        "LIBRELANE_SHA",
        "YOSYS_VERSION",
        "SKY130_PDK_HASH",
    ):
        assert f"--build-arg {arg}=" in mk


def test_makefile_dockerfile_exists():
    mk = (ROOT / "Makefile").read_text()
    m = re.search(r"-f (images/\S+\.Dockerfile)", mk)
    assert m and (ROOT / m.group(1)).is_file()


def test_ibex_source_patch_is_wired_and_scoped():
    patch = (D / "source.patch").read_text()
    assert "--- a/rtl/ibex_top.sv" in patch and "+++ b/rtl/ibex_top.sv" in patch
    assert "+    assign unused_scramble_inputs =" in patch
    sh = (ROOT / "tools/flows/run_block.sh").read_text()
    assert 'git -C "$RUN/src" apply' in sh and "! -name source.patch" in sh
    # patch is applied only after the pinned-rev check and before .git is removed
    assert (
        sh.index("fetched rev != pinned rev")
        < sh.index('source.patch"')
        < sh.index('rm -rf "$RUN/src/.git"')
    )
    assert not (ROOT / "tools/flows/uart_tx/source.patch").exists()


LARGER = yaml.safe_load((ROOT / "eval/suites/p2_signoff_blocks.yaml").read_text())["blocks"]


def test_larger_signoff_flow_configs_match_blocks():
    assert len(LARGER) >= 3
    for b in LARGER:
        d = ROOT / f"tools/flows/{b['name']}"
        assert b["flow_config"] == f"tools/flows/{b['name']}/config.yaml"
        cfg = yaml.safe_load((d / "config.yaml").read_text())
        assert (
            cfg["DESIGN_NAME"] == b["top"] and cfg["CLOCK_PORT"] == "clk"
        )  # eval/p2.py assumes clk
        files = [f.removeprefix("dir::") for f in cfg["VERILOG_FILES"]]
        assert files == [f"src/{f}" for f in b["files"]]
        env = (d / "source.env").read_text()
        assert re.search(rf"^REV={b['rev']}$", env, re.M)
        assert f"https://github.com/{b['source'].removeprefix('git:')}" in env
        assert re.fullmatch(r"[0-9a-f]{40}", b["rev"])


def test_larger_signoff_blocks_are_fetched_by_the_p2_targets():
    mk = (ROOT / "Makefile").read_text()
    suite = yaml.safe_load((ROOT / "eval/suites/p2_verify_signoff.yaml").read_text())
    p2 = re.search(r"^P2_BLOCKS := (.+)$", mk, re.M).group(1).split()
    assert {c["block"] for c in suite["signoff_cases"]} == set(p2)
    assert "for b in $(P2_BLOCKS)" in mk and "for b in uart_tx fifo_sync alu32;" not in mk
