import json

import pytest

from adapters.open.backend import OpenBackend
from adapters.open.runner import DockerRunner, RunOutcome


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


@pytest.fixture
def rtl(tmp_path):
    f = tmp_path / "a.v"
    f.write_text("module t; endmodule")
    return str(f)


def test_synth_ok(tmp_path, rtl):
    r = FakeRunner(
        files={
            "t.synth.v": "module t; endmodule",
            "stat.rpt": "5 cells\nChip area for module '\\t': 9.5\n",
        }
    )
    res = OpenBackend(r, tmp_path / "w").synthesize([rtl], "t", {"clock_period_ns": 10})
    assert res.status == "ok" and res.metrics["area_um2"] == 9.5 and "netlist" in res.artifacts
    script = (tmp_path / "w").glob("synth-*/synth.ys")
    assert "-D 10000" in next(script).read_text()


def test_synth_rejected_is_fail_with_diagnosis(tmp_path, rtl):
    r = FakeRunner(exit_code=1, log="a.v:1: ERROR: syntax error\n")
    res = OpenBackend(r, tmp_path / "w").synthesize([rtl], "t", {})
    assert res.status == "fail" and res.violations[0]["line"] == 1


def test_synth_infra_failure_is_error(tmp_path, rtl):
    assert (
        OpenBackend(FakeRunner(exit_code=125), tmp_path / "w").synthesize([rtl], "t", {}).status
        == "error"
    )
    assert (
        OpenBackend(FakeRunner(exit_code=1, log="boom"), tmp_path / "w")
        .synthesize([rtl], "t", {})
        .status
        == "error"
    )
    assert (
        OpenBackend(FakeRunner(exit_code=124, timed_out=True), tmp_path / "w")
        .synthesize([rtl], "t", {})
        .status
        == "error"
    )


@pytest.mark.parametrize("top", ["t; shell rm -rf /", "a b", "", "1x"])
def test_synth_rejects_injection_in_top(tmp_path, rtl, top):
    r = FakeRunner()
    res = OpenBackend(r, tmp_path / "w").synthesize([rtl], top, {})
    assert res.status == "error" and r.argv is None


def test_synth_rejects_unknown_cfg_and_missing_file(tmp_path, rtl):
    b = OpenBackend(FakeRunner(), tmp_path / "w")
    assert b.synthesize([rtl], "t", {"evil": 1}).violations[0]["kind"] == "bad_input"
    assert b.synthesize([str(tmp_path / "nope.v")], "t", {}).violations[0]["kind"] == "bad_input"


def _pnr_files(drc=0):
    m = {
        "timing__setup__ws": 0.5,
        "magic__drc_error__count": drc,
        "klayout__drc_error__count": 0,
        "design__lvs_error__count": 0,
    }
    return {
        "runs/pnr/final/metrics.json": json.dumps(m),
        "runs/pnr/final/gds/t.gds": "x",
        "runs/pnr/final/odb/t.odb": "x",
    }


def test_pnr_ok(tmp_path, rtl):
    r = FakeRunner(files=_pnr_files())
    res = OpenBackend(r, tmp_path / "w").place_route(
        rtl, {"design_name": "t", "clock_period_ns": 10}
    )
    assert res.status == "ok" and {"gds", "odb", "metrics"} <= set(res.artifacts)
    # json_h comes from Yosys.JsonHeader; the netlist is already synthesized
    assert r.argv[r.argv.index("--from") + 1] == "Yosys.JsonHeader"
    assert r.argv[r.argv.index("--skip") + 1] == "Yosys.Synthesis"
    assert res.metrics["wns_ns"] == 0.5


def test_pnr_drc_violation_is_fail(tmp_path, rtl):
    res = OpenBackend(FakeRunner(files=_pnr_files(drc=3)), tmp_path / "w").place_route(
        rtl, {"design_name": "t", "clock_period_ns": 10}
    )
    assert res.status == "fail" and res.violations[0]["kind"] == "drc"


def test_pnr_no_output_is_error_and_bad_cfg(tmp_path, rtl):
    b = OpenBackend(FakeRunner(exit_code=1), tmp_path / "w")
    assert b.place_route(rtl, {"design_name": "t", "clock_period_ns": 10}).status == "error"
    assert b.place_route(rtl, {"design_name": "t"}).violations[0]["kind"] == "bad_input"


def test_docker_command_is_sandboxed(tmp_path):
    cmd = DockerRunner(image="img", uid=1000, gid=1000).command(["yosys"], tmp_path, 60, "n")
    for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "no-new-privileges"):
        assert flag in cmd
    assert cmd[-4:] == ["img", "timeout", "60", "yosys"]


def test_synth_script_ties_and_buffers_before_stat(tmp_path, rtl):
    r = FakeRunner(files={"t.synth.v": "module t; endmodule", "stat.rpt": "1 cells\n"})
    OpenBackend(r, tmp_path / "w").synthesize([rtl], "t", {})
    s = next((tmp_path / "w").glob("synth-*/synth.ys")).read_text().splitlines()
    idx = {
        k: i
        for i, line in enumerate(s)
        for k in ("hilomap", "splitnets", "insbuf", "tee")
        if line.startswith(k)
    }
    assert idx["hilomap"] < idx["splitnets"] < idx["insbuf"] < idx["tee"]
    assert "sky130_fd_sc_hd__conb_1 HI" in s[idx["hilomap"]]


def test_pnr_combinational_block_has_null_clock_port(tmp_path, rtl):
    r = FakeRunner(files=_pnr_files())
    b = OpenBackend(r, tmp_path / "w")
    res = b.place_route(rtl, {"design_name": "t", "clock_port": None, "clock_period_ns": 10})
    assert res.status == "ok"
    cfg = json.loads(next((tmp_path / "w").glob("pnr-*/config.json")).read_text())
    assert cfg["CLOCK_PORT"] is None
    bad = b.place_route(rtl, {"design_name": "t", "clock_port": "c; rm", "clock_period_ns": 10})
    assert bad.violations[0]["kind"] == "bad_input"
