from adapters.contract import StageResult
from adapters.open.flow import flow_ok, run_flow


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
    assert b.calls[0][3] == {"clock_period_ns": 8.0}
    assert b.calls[1][1] == "file:///n.v"
    assert b.calls[1][2]["clock_port"] is None and b.calls[1][2]["clock_period_ns"] == 8.0


def test_stops_after_failed_synthesis():
    b = Stub(synth_status="fail")
    res = run_flow(b, ["a.v"], "t")
    assert set(res) == {"synth"} and not flow_ok(res)
    assert [c[0] for c in b.calls] == ["synth"]


def test_pnr_failure_is_not_ok():
    assert not flow_ok(run_flow(Stub(pnr_status="fail"), ["a.v"], "t"))
