import json

from adapters.contract import StageResult
from adapters.open.flow import differing, flow_ok, image_info, main, outputs, run_flow
from adapters.open.runner import RunOutcome


class Stub:
    def __init__(self, synth_status="ok", pnr_status="ok"):
        self.s, self.p, self.calls = synth_status, pnr_status, []

    def synthesize(self, rtl, top, cfg):
        self.calls.append(("synth", rtl, top, cfg))
        return StageResult(status=self.s, exit_code=0, artifacts={"netlist": "file:///n.v"})

    def place_route(self, netlist, cfg):
        self.calls.append(("pnr", netlist, cfg))
        return StageResult(status=self.p, exit_code=0, artifacts={"gds": "file:///t.gds"})


def test_chains_netlist_and_clock_into_pnr():
    b = Stub()
    res = run_flow(b, ["a.v"], "t", clock_port=None, clock_period_ns=8.0)
    assert flow_ok(res)
    assert b.calls[0][3] == {"clock_period_ns": 8.0, "pdk": "sky130"}
    assert b.calls[1][1] == "file:///n.v"
    assert b.calls[1][2]["clock_port"] is None and b.calls[1][2]["clock_period_ns"] == 8.0


def test_stops_after_failed_synthesis():
    b = Stub(synth_status="fail")
    res = run_flow(b, ["a.v"], "t")
    assert set(res) == {"synth"} and not flow_ok(res)
    assert [c[0] for c in b.calls] == ["synth"]


def test_pnr_failure_is_not_ok():
    assert not flow_ok(run_flow(Stub(pnr_status="fail"), ["a.v"], "t"))


def test_pdk_is_passed_to_both_stages_and_signoff_clean_reads_metrics():
    from adapters.open.flow import signoff_clean

    b = Stub()
    res = run_flow(b, ["a.v"], "t", pdk="gf180")
    assert b.calls[0][3]["pdk"] == "gf180" and b.calls[1][2]["pdk"] == "gf180"
    assert signoff_clean(res) == (True, False, False)  # stub reports no signoff metrics
    res["pnr"].metrics.update(drc_clean=1.0, lvs_clean=1.0)
    assert signoff_clean(res) == (True, True, True)
    assert signoff_clean({}) == (False, False, False)


def _gds(stamp: int, x: int = 100) -> bytes:
    def rec(rtype, dtype, payload=b""):
        return (4 + len(payload)).to_bytes(2, "big") + bytes([rtype, dtype]) + payload

    ts = bytes([0, stamp]) * 12
    return b"".join(
        [rec(0x00, 2, b"\x02\x58"), rec(0x01, 2, ts), rec(0x05, 2, ts),
         rec(0x10, 3, x.to_bytes(4, "big")), rec(0x07, 0), rec(0x04, 0)]
    )  # fmt: skip


class FakeBackend:
    """Stands in for OpenBackend: real files on disk, one `n`-th run at a time."""

    def __init__(self, root, *, wobble=None):
        self.root, self.wobble, self.n = root, wobble, 0
        self.runner = self

    def _job(self, stage):
        job = self.root / f"{stage}-{len(list(self.root.iterdir()))}"
        job.mkdir()
        return job

    def run(self, argv, workdir, timeout_s, log_name):  # the Runner side: `cat tool-versions`
        (workdir / log_name).write_text("Yosys 0.62\nlibrelane 3.0.17\n")
        return RunOutcome(exit_code=0)

    def synthesize(self, rtl, top, cfg):
        self.n += 1
        nl = self._job("synth") / "n.v"
        nl.write_text(f"module t; // {self.n if self.wobble == 'netlist' else 0}\nendmodule\n")
        status = "fail" if self.wobble == "fail" else "ok"
        return StageResult(status=status, exit_code=0, artifacts={"netlist": nl.as_uri()})

    def place_route(self, netlist, cfg):
        gds = self._job("pnr") / "t.gds"
        gds.write_bytes(_gds(stamp=self.n, x=100 + (self.n if self.wobble == "geometry" else 0)))
        return StageResult(
            status="ok", exit_code=0, artifacts={"gds": gds.as_uri()}, metrics={"wns_ns": 0.5}
        )


def test_outputs_digest_netlist_gds_and_metrics(tmp_path):
    b = FakeBackend(tmp_path)
    o = outputs(run_flow(b, ["a.v"], "t"))
    assert set(o) == {"netlist_sha256", "gds_digest", "metrics"} and o["metrics"] == {"wns_ns": 0.5}
    assert outputs({}) == {}


def test_differing_names_what_changed():
    a = {"manifest": {"m": 1}, "outputs": {"gds_digest": "x", "metrics": {"w": 1}}}
    assert differing(a, a) == []
    b = {"manifest": {"m": 2}, "outputs": {"gds_digest": "y", "metrics": {"w": 1}}}
    assert differing(a, b) == ["manifest", "gds_digest"]
    assert differing(a, {**a, "outputs": {}}) == ["gds_digest", "metrics"]


def _run_main(tmp_path, monkeypatch, wobble, repeat=2):
    import adapters.open.backend as be

    rtl = tmp_path / "a.v"
    rtl.write_text("module t; endmodule\n")
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.setattr(be, "OpenBackend", lambda: FakeBackend(root, wobble=wobble))
    out = tmp_path / "r.json"
    argv = ["--rtl", str(rtl), "--top", "t", "--repeat", str(repeat), "--out", str(out)]
    return main(argv), json.loads(out.read_text())


def test_repeat_passes_when_only_the_gds_dates_differ(tmp_path, monkeypatch):
    rc, rec = _run_main(tmp_path, monkeypatch, wobble=None)  # stamp differs run to run
    assert rc == 0 and rec["ok"] and rec["repro"] == {"runs": 2, "identical": True, "differing": []}
    assert rec["manifest"]["tool_versions"]["image_tools_sha256"]
    assert rec["image_tool_versions"] == ["Yosys 0.62", "librelane 3.0.17"]


def test_repeat_fails_and_names_the_output_that_differs(tmp_path, monkeypatch):
    for wobble, key in (("netlist", "netlist_sha256"), ("geometry", "gds_digest")):
        sub = tmp_path / wobble
        sub.mkdir()
        rc, rec = _run_main(sub, monkeypatch, wobble=wobble)
        assert rc == 1 and not rec["ok"] and rec["repro"]["differing"] == [key]


def test_record_keeps_every_runs_digests_and_failure_prints_them(tmp_path, monkeypatch, capsys):
    rc, rec = _run_main(tmp_path, monkeypatch, wobble="netlist")
    assert rc == 1 and len(rec["run_records"]) == 2
    a, b = (r["outputs"]["netlist_sha256"] for r in rec["run_records"])
    assert a != b
    shown = capsys.readouterr().out
    assert "netlist_sha256" in shown and a in shown and b in shown


def test_single_run_has_no_repro_verdict(tmp_path, monkeypatch):
    rc, rec = _run_main(tmp_path, monkeypatch, wobble=None, repeat=1)
    assert rc == 0 and "repro" not in rec


def test_repeat_stops_and_fails_when_the_flow_fails(tmp_path, monkeypatch):
    rc, rec = _run_main(tmp_path, monkeypatch, wobble="fail")
    assert rc == 1 and rec["repro"] == {"runs": 1, "identical": False, "differing": []}


def test_image_info_pins_the_image_id_and_refuses_an_unreadable_image(tmp_path, monkeypatch):
    import subprocess

    import pytest

    b = FakeBackend(tmp_path)
    assert image_info(b) == {
        "image": "",
        "image_id": "",
        "tool_versions": ["Yosys 0.62", "librelane 3.0.17"],
    }
    b.image = "wl/tools:test"

    def inspect(rc, out):
        return lambda cmd, **_: subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", inspect(0, "sha256:abc\n"))
    assert image_info(b)["image_id"] == "sha256:abc"
    monkeypatch.setattr(subprocess, "run", inspect(1, ""))
    with pytest.raises(RuntimeError, match="image ID"):
        image_info(b)
    b.run = lambda *a, **k: RunOutcome(exit_code=125)  # docker could not start the container
    with pytest.raises(RuntimeError, match="tool-versions"):
        image_info(b)


def test_differing_treats_nan_metrics_as_equal():
    nan = float("nan")
    a = {"manifest": {}, "outputs": {"metrics": {"wns_ns": nan, "area_um2": 1.0}}}
    b = {"manifest": {}, "outputs": {"metrics": {"wns_ns": nan, "area_um2": 1.0}}}
    assert differing(a, b) == []
    b["outputs"]["metrics"]["area_um2"] = 2.0
    assert differing(a, b) == ["metrics"]


def test_bare_flow_repro_has_a_default_design():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    mk = (root / "Makefile").read_text()
    assert "flow-repro: RTL ?= tools/flows/repro/repro_counter.v" in mk
    assert "flow-repro: TOP ?= repro_counter" in mk
    assert "flow-repro: image\n" in mk  # a clean checkout builds the pinned image first
    assert "module repro_counter" in (root / "tools/flows/repro/repro_counter.v").read_text()
