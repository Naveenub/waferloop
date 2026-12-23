import json

import pytest

from adapters.open.backend import OpenBackend
from adapters.open.parsers import (
    parse_sim_log,
    parse_verilator_log,
    signoff_flags,
)
from adapters.open.test_backend import FakeRunner


@pytest.fixture
def rtl(tmp_path):
    f = tmp_path / "a.v"
    f.write_text("module t; endmodule")
    return str(f)


def _be(tmp_path, **kw):
    return OpenBackend(FakeRunner(**kw), tmp_path / "w")


# ---- parsers -------------------------------------------------------------------------------
def test_verilator_log_parse():
    log = (
        "%Error: /work/src/000_a.v:3:5: syntax error, unexpected ';'\n"
        "%Warning-UNUSED: /work/src/000_a.v:9:1: Signal is not used: 'x'\n"
        "%Error: Exiting due to 1 error(s)\n"
    )
    v = parse_verilator_log(log)
    assert v[0]["kind"] == "lint_error" and v[0]["line"] == 3 and v[0]["file"].endswith("a.v")
    assert v[1]["severity"] == "warning" and v[1]["rule"] == "UNUSED"
    assert v[2]["severity"] == "error" and v[2]["line"] == 0


def test_sim_log_requires_pass_token_and_no_fail():
    assert parse_sim_log("TEST PASSED\n") == (True, [])
    ok, v = parse_sim_log("FAIL: dout=3 expected 4\nTEST PASSED\n")
    assert not ok and v[0]["kind"] == "sim_fail"
    assert parse_sim_log("") == (False, [])  # silence (hang) is not a pass


def test_signoff_flags_absent_is_not_clean():
    k = ("drc_count", "klayout_drc_count")
    assert signoff_flags({"drc_count": 0, "klayout_drc_count": 0}, k, ("lvs_error_count",)) == (
        True,
        False,
    )
    assert signoff_flags({"drc_count": 0}, k, ("lvs_error_count",)) == (False, False)
    assert signoff_flags({"drc_count": 1, "klayout_drc_count": 0}, k, ())[0] is False


# ---- lint ----------------------------------------------------------------------------------
def test_lint_ok_with_warnings(tmp_path, rtl):
    r = _be(tmp_path, log="%Warning-UNUSED: /work/src/000_a.v:2:1: unused\n").lint([rtl], "t", {})
    assert r.status == "ok" and r.violations[0]["severity"] == "warning"


def test_lint_error_is_fail_and_infra_is_error(tmp_path, rtl):
    bad = _be(tmp_path, exit_code=1, log="%Error: /work/src/000_a.v:1:1: syntax error\n")
    assert bad.lint([rtl], "t", {}).status == "fail"
    assert _be(tmp_path, exit_code=125).lint([rtl], "t", {}).status == "error"
    assert _be(tmp_path, exit_code=1, log="boom").lint([rtl], "t", {}).status == "error"


def test_lint_argv_and_input_validation(tmp_path, rtl):
    r = FakeRunner()
    OpenBackend(r, tmp_path / "w").lint([rtl], "t", {"defines": ["SYNTHESIS", "W=8"]})
    assert r.argv[:3] == ["verilator", "--lint-only", "-Wno-fatal"] and "-DW=8" in r.argv
    b = _be(tmp_path)
    assert b.lint([rtl], "t; rm", {}).violations[0]["kind"] == "bad_input"
    assert b.lint([rtl], "t", {"defines": ["X;rm -rf /"]}).violations[0]["kind"] == "bad_input"
    assert b.lint([rtl], "t", {"pdk": "nope"}).violations[0]["kind"] == "bad_input"


# ---- simulate ------------------------------------------------------------------------------
def test_simulate_pass_fail_and_silence(tmp_path, rtl):
    tb = tmp_path / "tb.sv"
    tb.write_text("module tb; endmodule")
    assert _be(tmp_path, log="TEST PASSED\n").simulate([rtl], str(tb), {}).status == "ok"
    f = _be(tmp_path, exit_code=1, log="FAIL: mismatch\n").simulate([rtl], str(tb), {})
    assert f.status == "fail" and f.violations[0]["kind"] == "sim_fail"
    quiet = _be(tmp_path, log="").simulate([rtl], str(tb), {})
    assert quiet.status == "fail" and "TEST PASSED" in quiet.violations[0]["message"]
    assert _be(tmp_path, exit_code=125).simulate([rtl], str(tb), {}).status == "error"
    assert (
        _be(tmp_path, exit_code=124, timed_out=True).simulate([rtl], str(tb), {}).status == "error"
    )


def test_simulate_builds_then_runs_with_testbench_last(tmp_path, rtl):
    tb = tmp_path / "tb.sv"
    tb.write_text("module tb; endmodule")
    r = FakeRunner(log="TEST PASSED\n")
    OpenBackend(r, tmp_path / "w").simulate([rtl], str(tb), {"tb_top": "tb"})
    assert r.argv[:2] == ["bash", "-c"]
    cmd = r.argv[2]
    assert "--binary --timing" in cmd and "--top-module tb" in cmd and cmd.endswith("/work/obj/sim")
    assert cmd.index("000_a.v") < cmd.index("001_tb.sv")


def test_simulate_rejects_bad_tb_top(tmp_path, rtl):
    assert (
        _be(tmp_path).simulate([rtl], rtl, {"tb_top": "x y"}).violations[0]["kind"] == "bad_input"
    )


# ---- PDK-aware synthesis and place-and-route -----------------------------------------------
@pytest.mark.parametrize(
    ("pdk", "cell", "lib"),
    [
        ("sky130", "sky130_fd_sc_hd__conb_1 HI", "sky130_fd_sc_hd__tt_025C_1v80.lib"),
        ("gf180", "gf180mcu_fd_sc_mcu7t5v0__tieh Z", "gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib"),
        ("ihp_sg13g2", "sg13g2_tiehi L_HI", "sg13g2_stdcell_typ_1p20V_25C.lib"),
    ],
)
def test_synth_script_uses_selected_pdk(tmp_path, rtl, pdk, cell, lib):
    r = FakeRunner(files={"t.synth.v": "module t; endmodule", "stat.rpt": "1 cells\n"})
    OpenBackend(r, tmp_path / "w").synthesize([rtl], "t", {"pdk": pdk})
    script = next((tmp_path / "w").glob("synth-*/synth.ys")).read_text()
    assert cell in script and lib in script
    other = {"sky130": "gf180", "gf180": "sky130", "ihp_sg13g2": "sky130"}[pdk]
    assert other not in script.replace("sg13g2", "")


@pytest.mark.parametrize(("pdk", "cell"), [
    ("sky130", "sky130_fd_sc_hd__sdfxtp_1"),
    ("gf180", "gf180mcu_fd_sc_mcu7t5v0__oai33_2"),
    ("ihp_sg13g2", "sg13g2_dfrbp_2"),
])  # fmt: skip
def test_synth_script_excludes_dont_use_cells(tmp_path, rtl, pdk, cell):
    r = FakeRunner(files={"t.synth.v": "module t; endmodule", "stat.rpt": "1 cells\n"})
    OpenBackend(r, tmp_path / "w").synthesize([rtl], "t", {"pdk": pdk, "clock_period_ns": 8.0})
    lines = next((tmp_path / "w").glob("synth-*/synth.ys")).read_text().splitlines()
    for prefix in ("dfflibmap -liberty", "abc -liberty"):
        line = next(ln for ln in lines if ln.startswith(prefix))
        assert f" -dont_use {cell}" in line
    # the stat line reports against the same liberty and takes no exclusions
    assert "-dont_use" not in next(ln for ln in lines if ln.startswith("tee -o"))


def test_synth_include_dirs_defines_and_slang(tmp_path, rtl):
    inc = tmp_path / "inc"
    inc.mkdir()
    (inc / "defs.vh").write_text("`define X 1")
    r = FakeRunner(files={"t.synth.v": "module t; endmodule", "stat.rpt": "1 cells\n"})
    b = OpenBackend(r, tmp_path / "w")
    b.synthesize([rtl], "t", {"include_dirs": [str(inc)], "defines": ["SYNTHESIS"]})
    job = next((tmp_path / "w").glob("synth-*"))
    assert (job / "src" / "inc" / "0" / "defs.vh").is_file()
    s = (job / "synth.ys").read_text().splitlines()[0]
    assert s.startswith("read_verilog -sv") and "-DSYNTHESIS" in s and "-I/work/src/inc/0" in s


@pytest.mark.parametrize(
    ("version", "plugin"),
    [("Yosys 0.50+1 (git sha1 abc)", True), ("Yosys 0.66 (git sha1 abc)", True),
     ("Yosys 0.67 (git sha1 abc)", False), ("Yosys 1.2", False), ("garbage", True)],
)  # fmt: skip
def test_slang_frontend_loads_plugin_only_on_yosys_before_0_67(tmp_path, rtl, version, plugin):
    inc = tmp_path / "inc"
    inc.mkdir()
    r = FakeRunner(log=version, files={"t.synth.v": "module t; endmodule", "stat.rpt": "1 cells\n"})
    b = OpenBackend(r, tmp_path / "w")
    b.synthesize([rtl], "t", {"frontend": "slang", "include_dirs": [str(inc)], "defines": ["S"]})
    job = next((tmp_path / "w").glob("synth-*"))
    lines = (job / "synth.ys").read_text().splitlines()
    assert (lines[0] == "plugin -i slang") is plugin
    read = next(ln for ln in lines if ln.startswith("read_slang"))
    assert read.startswith("read_slang --top t -DS -I/work/src/inc/0 /work/src/000_a.v")
    b.synthesize([rtl], "t", {"frontend": "slang"})  # probe result is cached per backend
    assert sum(1 for _ in (tmp_path / "w").glob("probe-*")) == 1


def test_synth_rejects_missing_include_dir(tmp_path, rtl):
    r = _be(tmp_path).synthesize([rtl], "t", {"include_dirs": [str(tmp_path / "nope")]})
    assert r.violations[0]["kind"] == "bad_input"


def _pnr(extra=None):
    m = {
        "timing__setup__ws": 0.5,
        "magic__drc_error__count": 0,
        "klayout__drc_error__count": 0,
        "design__lvs_error__count": 0,
        **(extra or {}),
    }
    return {"runs/pnr/final/metrics.json": json.dumps(m), "runs/pnr/final/gds/t.gds": "x"}


@pytest.mark.parametrize(
    ("pdk", "name"), [("sky130", "sky130A"), ("gf180", "gf180mcuD"), ("ihp_sg13g2", "ihp-sg13g2")]
)
def test_pnr_passes_librelane_pdk_name(tmp_path, rtl, pdk, name):
    r = FakeRunner(files=_pnr())
    OpenBackend(r, tmp_path / "w").place_route(
        rtl, {"pdk": pdk, "design_name": "t", "clock_period_ns": 10}
    )
    assert r.argv[r.argv.index("--pdk") + 1] == name
    cfg = json.loads(next((tmp_path / "w").glob("pnr-*/config.json")).read_text())
    from adapters.open.pdk import get_pdk

    assert cfg["FP_CORE_UTIL"] == get_pdk(pdk).default_core_util


def test_pnr_clean_flags_and_explicit_knobs(tmp_path, rtl):
    r = FakeRunner(files=_pnr())
    res = OpenBackend(r, tmp_path / "w").place_route(
        rtl, {"design_name": "t", "clock_period_ns": 10, "core_util": 25, "target_density_pct": 30}
    )
    assert (
        res.status == "ok" and res.metrics["drc_clean"] == 1.0 and res.metrics["lvs_clean"] == 1.0
    )
    cfg = json.loads(next((tmp_path / "w").glob("pnr-*/config.json")).read_text())
    assert cfg["FP_CORE_UTIL"] == 25 and cfg["PL_TARGET_DENSITY_PCT"] == 30


def test_pnr_missing_signoff_metric_is_not_clean(tmp_path, rtl):
    files = _pnr()
    m = json.loads(files["runs/pnr/final/metrics.json"])
    del m["design__lvs_error__count"]  # LVS step skipped
    files["runs/pnr/final/metrics.json"] = json.dumps(m)
    res = OpenBackend(FakeRunner(files=files), tmp_path / "w").place_route(
        rtl, {"design_name": "t", "clock_period_ns": 10}
    )
    assert res.status == "fail" and res.metrics["lvs_clean"] == 0.0
    assert any(v["kind"] == "signoff_missing" for v in res.violations)


def test_pnr_every_pdk_needs_every_required_drc_engine(tmp_path, rtl):
    files = _pnr()
    m = json.loads(files["runs/pnr/final/metrics.json"])
    del m["magic__drc_error__count"]  # Magic.DRC skipped or failed to report
    files["runs/pnr/final/metrics.json"] = json.dumps(m)
    for i, pdk in enumerate(("sky130", "gf180", "ihp_sg13g2")):
        res = OpenBackend(FakeRunner(files=files), tmp_path / str(i)).place_route(
            rtl, {"pdk": pdk, "design_name": "t", "clock_period_ns": 10}
        )
        assert res.status == "fail" and res.metrics["drc_clean"] == 0.0, pdk


def _synth_lines(tmp_path, rtl, pdk):
    r = FakeRunner(files={"t.synth.v": "module t; endmodule", "stat.rpt": "1 cells\n"})
    OpenBackend(r, tmp_path / "w").synthesize([rtl], "t", {"pdk": pdk})
    job = next((tmp_path / "w").glob("synth-*"))
    return job, (job / "synth.ys").read_text().splitlines()


def test_synth_ties_undefined_low_before_hilomap(tmp_path, rtl):
    _, s = _synth_lines(tmp_path, rtl, "sky130")
    assert s.index("setundef -zero") < next(i for i, ln in enumerate(s) if ln.startswith("hilomap"))


@pytest.mark.parametrize(("pdk", "cell"), [("sky130", "sky130_fd_sc_hd__dlxtn_1"),
                                           ("gf180", "gf180mcu_fd_sc_mcu7t5v0__latq_1"),
                                           ("ihp_sg13g2", "sg13g2_dllrq_1")])  # fmt: skip
def test_synth_maps_latches_before_dfflibmap(tmp_path, rtl, pdk, cell):
    job, s = _synth_lines(tmp_path, rtl, pdk)
    assert s.index("techmap -map /work/latch_map.v") < next(
        i for i, ln in enumerate(s) if ln.startswith("dfflibmap")
    )
    assert cell in (job / "latch_map.v").read_text()


@pytest.mark.parametrize("pdk", ["sky130", "gf180", "ihp_sg13g2"])
def test_latch_map_uses_only_usable_cells_of_its_pdk(pdk):
    """Every cell a latch map instantiates belongs to the PDK's library and is not a dont-use cell (a mapped latch that
    P&R then drops would fail late, after synthesis looked fine)."""
    import re

    from adapters.open.backend import LATCH_MAP_DIR
    from adapters.open.pdk import get_pdk

    p = get_pdk(pdk)
    assert p.latch_map, pdk
    text = (LATCH_MAP_DIR / p.latch_map).read_text()
    cells = set(re.findall(r"^\s+(\w+)\s+_TECHMAP_", text, re.M))
    prefix = {
        "sky130": "sky130_fd_sc_hd__",
        "gf180": "gf180mcu_fd_sc_mcu7t5v0__",
        "ihp_sg13g2": "sg13g2_",
    }[pdk]
    assert cells and all(c.startswith(prefix) for c in cells)
    assert not cells & set(p.excluded_cells)


def test_gf180_latch_map_pins_and_polarity(tmp_path, rtl):
    """Pins and polarity from the cell library: E is active high, RN/SETN active low, so the negative-enable and
    active-high-reset variants go through an inverter."""
    job, _ = _synth_lines(tmp_path, rtl, "gf180")
    m = (job / "latch_map.v").read_text()
    assert ".E(E), .D(D), .Q(Q)" in m  # $_DLATCH_P_ -> latq_1
    assert ".E(~E), .D(D), .Q(Q)" in m  # $_DLATCH_N_ -> latq_1 behind an inverter
    assert ".RN(R)" in m and ".SETN(R)" in m and ".RN(~R)" in m and ".SETN(~R)" in m
