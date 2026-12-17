import json

import pytest

from adapters.open.backend import OpenBackend
from adapters.open.parsers import (
    parse_lcov,
    parse_magic_drc_report,
    parse_sby_log,
    parse_sta,
    parse_verilator_log,
)
from adapters.open.runner import RunOutcome


class FakeRunner:
    def __init__(self, exit_code=0, log="", files=None, timed_out=False):
        self.exit_code, self.log, self.files, self.timed_out = (
            exit_code,
            log,
            files or {},
            timed_out,
        )
        self.argv = None

    def run(self, argv, workdir, timeout_s, log_name):
        self.argv = list(argv)
        (workdir / log_name).write_text(self.log)
        for rel, text in self.files.items():
            (workdir / rel).parent.mkdir(parents=True, exist_ok=True)
            (workdir / rel).write_text(text)
        return RunOutcome(self.exit_code, self.timed_out)


def backend(tmp_path, **kw):
    return OpenBackend(FakeRunner(**kw), tmp_path / "w")


@pytest.fixture
def f(tmp_path):
    def make(name, text="module t; endmodule"):
        p = tmp_path / name
        p.write_text(text)
        return str(p)

    return make


# ---- parsers ------------------------------------------------------------------------------------
SBY_FAIL = """SBY 12:00:00 [prop] engine_0: ##   0:00:00  Checking assertions in step 3..
SBY 12:00:00 [prop] engine_0: ##   0:00:00  BMC failed!
SBY 12:00:00 [prop] engine_0: ##   0:00:00  Assert failed in top: props.v:5.3-5.30 (a_le9)
SBY 12:00:00 [prop] DONE (FAIL, rc=2)
"""


def test_sby_verdicts():
    p = parse_sby_log(SBY_FAIL)
    assert p["verdict"] == "FAIL" and p["cex_step"] == 3
    assert p["violations"][0]["rule"] == "a_le9" and p["violations"][0]["step"] == 3
    assert parse_sby_log("SBY [x] DONE (PASS, rc=0)")["verdict"] == "PASS"
    assert parse_sby_log("SBY [x] DONE (UNKNOWN, rc=4)")["verdict"] == "UNKNOWN"
    # sby pads the hour to width 2, so before 10:00 the clock has a single digit: "SBY  3:42:23".
    assert parse_sby_log("SBY  3:42:23 [prop] DONE (UNKNOWN, rc=4)")["verdict"] == "UNKNOWN"
    assert parse_sby_log("SBY [x] Starting\nSegmentation fault")["verdict"] is None


def test_sby_cover_lines():
    log = (
        "SBY [p] engine_0: Reached cover statement at a.v:3.1-3.9 in step 5.\n"
        "SBY [p] engine_0: Unreached cover statement at a.v:4.1-4.9.\n"
        "SBY [p] DONE (FAIL, rc=2)\n"
    )
    p = parse_sby_log(log)
    assert p["reached"] == 1 and p["unreached"] == 1
    assert p["violations"][0]["kind"] == "cover_unreached"


def test_sby_cover_lines_058_format():
    log = (
        "SBY 19:19:17 [/work/prop] engine_0: ##   0:00:00  Reached cover statement in step 11 at "
        "cov_formal: 001_cov.v:4.45-4.65 (_witness_.check_cover_001_cov_v_4_3)\n"
        "SBY 19:19:17 [/work/prop] engine_0: ##   0:00:00  Unreached cover statement at "
        "cov_formal: 001_cov.v:4.45-4.78 (_witness_.check_cover_001_cov_v_4_3)\n"
        "SBY 19:19:17 [/work/prop] DONE (FAIL, rc=2)\n"
    )
    p = parse_sby_log(log)
    assert p["reached"] == 1 and p["unreached"] == 1
    assert p["violations"][0]["file"] == "001_cov.v" and p["violations"][0]["line"] == 4


MAGIC = """top
----------------------------------------
Metal1 spacing < 0.14um (met1.2)
----------------------------------------
 1.000um 2.000um 1.100um 2.100um
 5.000um 6.000um 5.100um 6.100um
----------------------------------------
via enclosure (via.4a)
----------------------------------------
 9.000um 9.000um 9.100um 9.100um
----------------------------------------
[INFO] COUNT: 3
"""


def test_magic_drc_report_itemizes_rule_and_bbox():
    v = parse_magic_drc_report(MAGIC)
    assert [x["rule"] for x in v] == ["met1.2", "met1.2", "via.4a"]
    assert v[0]["bbox"] == {"x1": 1.0, "y1": 2.0, "x2": 1.1, "y2": 2.1}
    assert parse_magic_drc_report("top\n" + "-" * 40 + "\n[INFO] COUNT: 0\n") == []


def test_lcov_counts_only_dut_files_and_lists_holes():
    info = (
        "SF:src/000_a.v\nDA:1,3\nDA:2,0\nBRDA:2,0,0,1\nBRDA:2,0,1,0\nend_of_record\n"
        "SF:tb/000_tb.sv\nDA:1,0\nend_of_record\n"
    )
    c = parse_lcov(info, include="src/")
    assert c["lines"] == (1, 2) and c["branches"] == (1, 2)
    assert {h["type"] for h in c["holes"]} == {"line", "branch"}


def test_verilator_errors_and_sta_variants():
    v = parse_verilator_log(
        "%Error: src/000_a.v:3:5: syntax error, unexpected X\n%Warning-UNUSED: x"
    )
    assert len(v) == 1 and v[0]["line"] == 3
    m = parse_sta("wns max -0.12\ntns max -3.40\nworst slack max -0.12\nworst slack min 0.05\n")
    assert m == {"wns_ns": -0.12, "tns_ns": -3.4, "setup_ws_ns": -0.12, "hold_ws_ns": 0.05}
    assert parse_sta("wns -0.5")["wns_ns"] == -0.5  # older OpenSTA format still parses


# ---- formal -------------------------------------------------------------------------------------
def test_formal_pass_fail_unknown(tmp_path, f):
    args = ([f("a.v")], f("p.v"), {"top": "t"})
    ok = backend(tmp_path, log="SBY DONE (PASS, rc=0)").formal(*args)
    assert ok.status == "ok" and ok.metrics["proof_complete"] == 1.0
    bmc = backend(tmp_path, log="SBY DONE (PASS, rc=0)").formal(
        *args[:2], {"top": "t", "mode": "bmc"}
    )
    assert bmc.status == "ok" and bmc.metrics["proof_complete"] == 0.0  # bounded is not a proof
    bad = backend(tmp_path, exit_code=2, log=SBY_FAIL).formal(*args)
    assert bad.status == "fail" and bad.violations[0]["kind"] == "formal_cex"
    unk = backend(tmp_path, exit_code=4, log="SBY DONE (UNKNOWN, rc=4)").formal(*args)
    assert unk.status == "fail" and unk.violations[-1]["kind"] == "formal_inconclusive"


def test_formal_never_passes_without_a_verdict(tmp_path, f):
    r = backend(tmp_path, exit_code=0, log="").formal([f("a.v")], f("p.v"), {"top": "t"})
    assert r.status == "error"
    r = backend(tmp_path, exit_code=127, log="sby: not found").formal(
        [f("a.v")], f("p.v"), {"top": "t"}
    )
    assert r.status == "error" and r.violations[0]["kind"] == "tool_error"
    r = backend(tmp_path, timed_out=True).formal([f("a.v")], f("p.v"), {"top": "t"})
    assert r.status == "error" and r.violations[0]["kind"] == "timeout"


def test_sby_aigsmt_only_where_sby_accepts_it(tmp_path, f):
    # sby 0.58 raises "Unused option: aigsmt" in cover mode (only bmc/prove/live read it).
    b = backend(tmp_path, log="SBY DONE (PASS, rc=0)")
    for mode, want in (("prove", True), ("bmc", True), ("cover", False)):
        b.formal([f("a.v")], f("p.v"), {"top": "t", "mode": mode, "engine": "smtbmc_z3"})
        newest = max((tmp_path / "w").glob("formal-*/prop.sby"), key=lambda p: p.stat().st_mtime_ns)
        assert ("aigsmt z3" in newest.read_text()) is want, mode


def test_formal_writes_sby_and_validates_cfg(tmp_path, f):
    b = backend(tmp_path, log="SBY DONE (PASS, rc=0)")
    b.formal([f("a.v")], f("p.v"), {"top": "t", "depth": 7, "engine": "abc_pdr"})
    sby = next((tmp_path / "w").glob("formal-*/prop.sby")).read_text()
    assert "mode prove" in sby and "depth 7" in sby and "abc pdr" in sby and "prep -top t" in sby
    for bad in (
        {"top": "t; rm -rf /"},
        {"top": "t", "mode": "bmc", "engine": "abc_pdr"},
        {"top": "t", "depth": 0},
        {"top": "t", "extra": 1},
    ):
        assert backend(tmp_path).formal([f("a.v")], f("p.v"), bad).status == "error"


# ---- simulate -----------------------------------------------------------------------------------
INFO = "SF:src/000_a.v\nDA:1,1\nDA:2,1\nDA:3,0\nDA:4,0\nend_of_record\n"


def test_simulate_pass_with_coverage(tmp_path, f):
    log = "== WL_BUILD ==\n== WL_RUN ==\nWL_TEST_PASS\n== WL_RUN_EXIT:0 ==\n"
    r = backend(tmp_path, log=log, files={"coverage.info": INFO}).simulate(
        [f("a.v")], f("tb.sv"), {"top": "a"}
    )
    assert r.status == "ok" and r.metrics["coverage_pct"] == 50.0
    assert [v["line"] for v in r.violations] == [3, 4]
    assert r.violations[0]["file"] == "a.v" and r.violations[0]["severity"] == "warning"


def test_simulate_needs_exit_zero_and_the_pass_marker(tmp_path, f):
    run = "== WL_BUILD ==\n== WL_RUN ==\n"
    cases = [
        (0, run + "== WL_RUN_EXIT:0 ==\n", "test_no_pass_marker"),
        (134, run + "%Fatal: add mismatch\nWL_TEST_PASS\n", "test_failed"),
    ]
    for code, log, kind in cases:
        r = backend(tmp_path, exit_code=code, log=log).simulate(
            [f("a.v")], f("tb.sv"), {"top": "a"}
        )
        assert r.status == "fail" and r.violations[0]["kind"] == kind


def test_simulate_build_errors(tmp_path, f):
    log = "== WL_BUILD ==\n%Error: src/000_a.v:2:1: syntax error\n== WL_BUILD_FAILED:1 ==\n"
    r = backend(tmp_path, exit_code=1, log=log).simulate([f("a.v")], f("tb.sv"), {"top": "a"})
    assert r.status == "fail" and r.violations[0]["kind"] == "sim_build_error"
    assert r.violations[0]["file"] == "a.v"
    missing = "== WL_BUILD ==\nbash: verilator: command not found\n== WL_BUILD_FAILED:127 ==\n"
    r = backend(tmp_path, exit_code=127, log=missing).simulate([f("a.v")], f("tb.sv"), {"top": "a"})
    assert r.status == "error"


def test_simulate_rejects_bad_names(tmp_path, f):
    r = backend(tmp_path).simulate([f("a.v")], f("tb.sv"), {"top": "a", "tb_top": "x; rm"})
    assert r.status == "error" and r.violations[0]["kind"] == "bad_input"


# ---- sta / drc / lvs ----------------------------------------------------------------------------
def test_sta(tmp_path, f):
    clean = "wns max 0.00\ntns max 0.00\nworst slack max 0.40\nworst slack min 0.10\nWL_STA_DONE\n"
    r = backend(tmp_path, log=clean).sta(f("d.odb"), {"clock_period_ns": 10})
    assert r.status == "ok" and r.metrics["setup_ws_ns"] == 0.4
    tcl = next((tmp_path / "w").glob("sta-*/sta.tcl")).read_text()
    assert (
        "create_clock -name clk -period 10.0" in tcl and "sky130_fd_sc_hd__tt_025C_1v80.lib" in tcl
    )
    bad = "wns max -0.3\ntns max -2\nworst slack max -0.3\nworst slack min -0.1\nWL_STA_DONE\n"
    r = backend(tmp_path, log=bad).sta(f("d.odb"), {"clock_period_ns": 10})
    assert r.status == "fail" and {v["rule"] for v in r.violations} == {"setup", "hold"}
    assert backend(tmp_path, log="").sta(f("d.odb"), {"clock_period_ns": 10}).status == "error"
    assert (
        backend(tmp_path).sta(f("d.odb"), {"corner": "xx", "clock_period_ns": 1}).status == "error"
    )


def test_sta_needs_every_figure_and_the_end_marker(tmp_path, f):
    full = "wns max 0.00\ntns max 0.00\nworst slack max 0.40\nworst slack min 0.10\n"
    no_hold = "wns max 0.00\ntns max 0.00\nworst slack max 0.40\nWL_STA_DONE\n"
    for log in (
        full,
        no_hold,
    ):  # no end marker / no hold line: an unprinted hold slack is not "met"
        r = backend(tmp_path, log=log).sta(f("d.odb"), {"clock_period_ns": 10})
        assert r.status == "error" and r.violations[0]["kind"] == "tool_error"
    r = backend(tmp_path, log=full + "WL_STA_DONE\n", exit_code=1).sta(
        f("d.odb"), {"clock_period_ns": 10}
    )
    assert r.status == "error"


def test_sta_script_sets_wire_rc_before_estimating_parasitics(tmp_path, f):
    backend(tmp_path, log="").sta(f("d.odb"), {"clock_period_ns": 10})
    tcl = next((tmp_path / "w").glob("sta-*/sta.tcl")).read_text()
    assert tcl.index("set_wire_rc -signal") < tcl.index("estimate_parasitics -placement")
    assert tcl.index("report_worst_slack -min") < tcl.index("puts WL_STA_DONE")


def test_drc_log_saying_the_layout_did_not_load_is_never_clean(tmp_path, f):
    clean = "t\n" + "-" * 40 + "\n[INFO] COUNT: 0\n"
    for log in (
        "WL_DRC_FATAL no top cell\n",
        "File d.gds couldn't be read\n",
        "Cannot open d.gds\n",
    ):
        r = backend(tmp_path, log=log, files={"drc.rpt": clean}).drc(f("d.gds"), {"top": "t"})
        assert r.status == "error", log


def test_lvs_without_a_verdict_line_is_a_tool_error(tmp_path, f):
    for rpt in ("", "Reading netlist file\nCircuit 1 contains 3 devices\n"):
        r = backend(tmp_path, files={"lvs.rpt": rpt}).lvs(f("d.gds"), f("n.v"), {"top": "t"})
        assert r.status == "error", rpt
    r = backend(tmp_path, exit_code=1, files={"lvs.rpt": "Circuits match uniquely.\n"}).lvs(
        f("d.gds"), f("n.v"), {"top": "t"}
    )
    assert r.status == "error"


def test_drc(tmp_path, f):
    r = backend(tmp_path, files={"drc.rpt": MAGIC}).drc(f("d.gds"), {"top": "t"})
    assert r.status == "fail" and r.metrics["drc_count"] == 3 and len(r.violations) == 3
    clean = "t\n" + "-" * 40 + "\n[INFO] COUNT: 0\n"
    assert backend(tmp_path, files={"drc.rpt": clean}).drc(f("d.gds"), {"top": "t"}).status == "ok"
    # Magic crashed before writing the report: never a pass.
    assert backend(tmp_path).drc(f("d.gds"), {"top": "t"}).status == "error"


def test_drc_script_catches_up_and_guards_the_top_cell(tmp_path, f):
    backend(tmp_path, files={"drc.rpt": MAGIC}).drc(f("d.gds"), {"top": "t"})
    tcl = next((tmp_path / "w").glob("drc-*/drc.tcl")).read_text()
    assert tcl.index("drc check") < tcl.index("drc catchup") < tcl.index("drc listall why")
    # a top cell absent from the GDS must quit before the report (no COUNT line -> tool_error)
    assert "cellname list allcells] t] < 0" in tcl
    assert tcl.index("WL_DRC_FATAL") < tcl.index("COUNT")


def test_lvs_extract_script_uses_the_loaded_cell(tmp_path, f):
    backend(tmp_path, files={"lvs.rpt": "Circuits match uniquely.\n"}).lvs(
        f("d.gds"), f("n.v"), {"top": "t"}
    )
    tcl = next((tmp_path / "w").glob("lvs-*/extract.tcl")).read_text()
    assert "ext2spice -o /work/t.spice\n" in tcl and ".ext" not in tcl
    ng = next((tmp_path / "w").glob("lvs-*/lvs.tcl")).read_text()
    assert "sky130A_setup.tcl" in ng


def test_lvs(tmp_path, f):
    ok = backend(tmp_path, files={"lvs.rpt": "Circuits match uniquely.\n"}).lvs(
        f("d.gds"), f("n.v"), {"top": "t"}
    )
    assert ok.status == "ok" and ok.metrics["lvs_clean"] == 1.0
    bad = backend(tmp_path, files={"lvs.rpt": "Netlists do not match.\nNo matching net: x\n"}).lvs(
        f("d.gds"), f("n.v"), {"top": "t"}
    )
    assert bad.status == "fail" and bad.violations
    assert backend(tmp_path).lvs(f("d.gds"), f("n.v"), {"top": "t"}).status == "error"


# ---- place_route report-only mode ---------------------------------------------------------------
def _pnr(tmp_path, f, cfg, metrics, files=None, exit_code=0):
    files = {
        "runs/pnr/final/metrics.json": json.dumps(metrics),
        "runs/pnr/final/gds/t.gds": "gds",
        **(files or {}),
    }
    b = backend(tmp_path, exit_code=exit_code, files=files)
    return b, b.place_route(
        f("t.nl.v"), {"design_name": "t", "clock_port": "clk", "clock_period_ns": 10, **cfg}
    )


def test_pnr_report_only_and_overrides_reach_the_flow_config(tmp_path, f):
    b, r = _pnr(
        tmp_path, f, {"report_only": True, "overrides": {"DRT_OPT_ITERS": 64}},
        {"design__violations": 0},
    )  # fmt: skip
    cfg = json.loads(next((tmp_path / "w").glob("pnr-*/config.json")).read_text())
    assert cfg["DRT_OPT_ITERS"] == 64 and cfg["ERROR_ON_MAGIC_DRC"] is False
    assert cfg["DESIGN_NAME"] == "t"


def test_pnr_default_keeps_signoff_checkers_on(tmp_path, f):
    _pnr(tmp_path, f, {}, {})
    cfg = json.loads(next((tmp_path / "w").glob("pnr-*/config.json")).read_text())
    assert not any(k.startswith("ERROR_ON_") for k in cfg)


@pytest.mark.parametrize(
    "ov",
    [{"DESIGN_NAME": "x"}, {"lower": 1}, {"EXTRA_LEFS": "dir::/etc/passwd"}, {"A": "../x"}],
)
def test_pnr_overrides_cannot_clobber_core_config(tmp_path, f, ov):
    r = backend(tmp_path).place_route(
        f("t.nl.v"), {"design_name": "t", "overrides": ov, "clock_period_ns": 10}
    )
    assert r.status == "error" and r.violations[0]["kind"] == "bad_input"


def test_pnr_itemized_drc_and_lvs_classes(tmp_path, f):
    metrics = {
        "magic__drc_error__count": 3,
        "design__lvs_unmatched_net__count": 2,
        "design__lvs_error__count": 2,
        "antenna__violating__nets": 1,
    }
    _, r = _pnr(
        tmp_path, f, {"report_only": True}, metrics,
        files={"runs/pnr/50-magic-drc/reports/drc.magic.rpt": MAGIC},
    )  # fmt: skip
    assert r.status == "fail" and r.metrics["drc_count"] == 3
    assert sum(1 for v in r.violations if v.get("bbox")) == 3
    classes = {(v["kind"], v.get("rule")): v["severity"] for v in r.violations if not v.get("bbox")}
    assert classes[("lvs", "unmatched_net")] == "error"
    assert classes[("antenna", "nets")] == "warning"


def test_pnr_warning_classes_alone_do_not_fail_the_flow(tmp_path, f):
    signoff = {  # an absent signoff metric is never clean, so the fixture must report them
        "magic__drc_error__count": 0,
        "klayout__drc_error__count": 0,
        "design__lvs_error__count": 0,
    }
    _, r = _pnr(
        tmp_path, f, {},
        {**signoff, "antenna__violating__nets": 2, "design__max_slew_violation__count": 1},
    )  # fmt: skip
    assert r.status == "ok"
    assert {v["severity"] for v in r.violations} == {"warning"}


def test_sby_verdict_cannot_be_forged_or_contradicted():
    for log in (
        "DONE (PASS, rc=0)",  # not an sby line
        "SBY [p] engine_0: DONE (PASS, rc=0)",  # engine/design output
        "SBY [p] DONE (PASS, rc=0)\nSBY [p] DONE (FAIL, rc=2)",  # conflicting verdicts
        "SBY [p] DONE (PASS, rc=2)",  # PASS with a failing return code
    ):
        assert parse_sby_log(log)["verdict"] is None, log
