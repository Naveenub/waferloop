import json

import pytest

from adapters.open import parsers

# P1 acceptance tests, written ahead of the implementation: they need `OpenBackend.lint`, the
# PDK-aware synth/place_route, `parse_sim_log` and `signoff_flags`, none of which exist yet. Skip
# the module (visibly) until the P1 backend lands so P0's "CI green" is not held by P1 work; this
# guard turns itself off once `parse_sim_log` exists.
if not hasattr(parsers, "parse_sim_log"):
    pytest.skip("P1 backend not implemented yet (lint, PDK-aware flow)", allow_module_level=True)

from adapters.open.backend import OpenBackend  # noqa: E402
from adapters.open.parsers import (  # noqa: E402
    parse_sim_log,
    parse_verilator_log,
    signoff_flags,
)
from adapters.open.test_backend import FakeRunner  # noqa: E402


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
    assert s.startswith("read_verilog -sv") and "-D SYNTHESIS" in s and "-I/work/src/inc/0" in s
    b.synthesize([rtl], "t", {"frontend": "slang"})
    jobs = sorted((tmp_path / "w").glob("synth-*"), key=lambda p: p.stat().st_mtime)
    lines = (jobs[-1] / "synth.ys").read_text().splitlines()
    assert lines[0] == "plugin -i slang" and lines[1].startswith("read_slang --top t")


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


def test_pnr_ihp_needs_only_klayout_drc(tmp_path, rtl):
    files = _pnr()
    m = json.loads(files["runs/pnr/final/metrics.json"])
    del m["magic__drc_error__count"]
    files["runs/pnr/final/metrics.json"] = json.dumps(m)
    cfg = {"design_name": "t", "clock_period_ns": 10}
    ihp = OpenBackend(FakeRunner(files=files), tmp_path / "a").place_route(
        rtl, {"pdk": "ihp_sg13g2", **cfg}
    )
    sky = OpenBackend(FakeRunner(files=files), tmp_path / "b").place_route(rtl, cfg)
    assert ihp.status == "ok" and sky.status == "fail"
