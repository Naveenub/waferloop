"""HSMS collector against `hsms_peer.ToolPeer`: a second implementation of E37/E5 (no secsgem).

This is NOT a real tool or a vendor simulator. It removes one risk (the simulator and the collector sharing one library and
one reading of the standard) and exercises tool quirks the in-repo `HsmsEquipment` cannot show. The checklist item for a 
real run stays open.
"""

import time
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("secsgem")

from fab_ingest import MemorySink  # noqa: E402
from fab_ingest.dictionary import DataDictionary  # noqa: E402
from fab_ingest.hsms import HsmsCollector  # noqa: E402
from fab_ingest.hsms_peer import ToolPeer, U  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
TOOL = "ETCH-X"
TS = datetime(2026, 12, 11, 9, 30, 0, 500000, tzinfo=IST)


def _dict(tz: bool = False) -> DataDictionary:
    raw = {
        "variables": {"10": "lot_id", "11": "wafer_id", "12": "step", "13": "recipe_id",
                      "14": "chamber", "15": "clock"},
        "events": [
            {"ceid": 3101, "name": "ProcessStart", "role": "process_start", "rptid": 7001,
             "vids": [10, 11, 12, 13, 14, 15]},
            {"ceid": 3102, "name": "ProcessEnd", "role": "process_end", "rptid": 7002,
             "vids": [11, 14, 15]},
        ],
        "trace": {"501": "rf_power_W"},
    }  # fmt: skip
    if tz:
        raw["time"] = {"utc_offset": "+0530"}
    return DataDictionary.from_dict(raw)


START = {"lot_id": "L1", "wafer_id": "W1", "step": "etch", "recipe_id": "R9", "chamber": "A"}
END = {"wafer_id": "W1", "chamber": "A"}


class Rig:
    def __init__(self, uuid_tenant, **peer_kw):
        from uuid import uuid4

        self.dd = _dict(tz=peer_kw.get("gem_clock", False))
        self.peer = ToolPeer(self.dd, **peer_kw).start()
        self.sink = MemorySink()
        self.col_kw = {}
        self.tenant = uuid4()
        self.eq = uuid4()

    def collector(self, **kw) -> HsmsCollector:
        self.col = HsmsCollector(
            {TOOL: ("127.0.0.1", self.peer.port)}, self.tenant, {TOOL: self.eq}, self.sink,
            default_dictionary=self.dd, setup_reports=True, **kw,
        )  # fmt: skip
        return self.col

    def close(self):
        col = getattr(self, "col", None)
        self.peer.stop()
        if col:
            col.stop()


@pytest.fixture
def rig_factory():
    rigs = []

    def make(**peer_kw):
        r = Rig(None, **peer_kw)
        rigs.append(r)
        return r

    yield make
    for r in rigs:
        r.close()


def _run_wafer(r: Rig, n_before: int = 0) -> None:
    assert r.peer.event(3101, START, TS)
    assert r.peer.event(3102, END, TS + timedelta(seconds=60))
    assert r.col.wait_for(n_before + 2), f"received {r.col.received}"
    assert not r.col.ingestor.result.rejected, r.col.ingestor.result.rejected
    evs = r.sink.topics["eqp.events"]
    assert len(evs) >= 2


@pytest.mark.parametrize("u4", [False, True])
def test_default_ids_against_a_peer_that_demands_u4(rig_factory, u4):
    r = rig_factory(u4_only=True)
    col = r.collector(u4_ids=u4)
    if not u4:  # the peer refuses U1/U2 IDs, so the host must fail loudly, never run silent
        with pytest.raises(ConnectionError, match="refused, ACK=2"):
            col.start(timeout=8)
        return
    col.start(timeout=8)
    _run_wafer(r)
    assert all(ack == 0 for _, ack in r.peer.acks)


def test_tool_that_opens_with_s1f13_reaches_communicating(rig_factory):
    r = rig_factory(s1f13_first=True)
    r.collector().start(timeout=8)
    assert r.peer.communicating.wait(5), "tool never got COMMACK 0 to its S1F13"
    _run_wafer(r)


def test_gem_16_digit_clock_with_declared_offset(rig_factory):
    r = rig_factory(gem_clock=True)
    r.collector().start(timeout=8)
    _run_wafer(r)
    got = {e["name"]: e for e in r.sink.topics["eqp.events"]}
    assert datetime.fromisoformat(got["ProcessStart"]["ts"]) == TS.replace(microsecond=500000)


@pytest.mark.parametrize("opts", [{"tx_chunk": 1}, {"tx_chunk": 7}, {"coalesce": True}])
def test_tcp_gives_no_message_boundaries(rig_factory, opts):
    r = rig_factory(**opts)
    r.collector().start(timeout=8)
    _run_wafer(r)


def test_tool_linktest_is_answered_and_session_survives(rig_factory):
    r = rig_factory(linktest_every=0.2)
    r.collector().start(timeout=8)
    time.sleep(0.9)
    assert r.peer.linktest_rsp >= 3, "host did not answer the tool's LINKTEST.req"
    _run_wafer(r)


def test_unknown_primaries_from_the_tool_do_not_break_the_session(rig_factory):
    r = rig_factory()
    r.collector().start(timeout=8)
    # S5F1 alarm and S10F1 terminal request are not handled by this host
    for s, f in ((5, 1), (10, 1)):
        reply = r.peer.poke(s, f, [b"\x80", U(1, 4), "alarm"])
        assert reply is None or reply[0][1] in (0, 2), reply  # abort S{s}F0 or an S9 report
    _run_wafer(r)


def test_trace_data_from_the_peer_decodes(rig_factory):
    r = rig_factory()
    r.collector().start(timeout=8)
    r.peer.trace("rf_power_W", "A", 1234.5, TS)
    assert r.col.wait_for(1)
    rec = r.sink.topics["eqp.trace.raw"][0]
    assert rec["value"] == 1234.5 and rec["param"] == "rf_power_W"


def test_online_request_gets_onlack_0_then_2(rig_factory):
    r = rig_factory()
    r.collector(request_online=True).start(timeout=8)
    assert ("S1F18", 0) in r.peer.acks
    r.col._go_online(TOOL, r.col._handlers[TOOL])
    assert ("S1F18", 2) in r.peer.acks


def test_reports_are_set_up_again_after_the_tool_power_cycles(rig_factory):
    """A tool that forgets host-defined reports on reconnect must be configured again."""
    r = rig_factory(forget_setup=True)
    r.collector().start(timeout=8)
    _run_wafer(r)
    r.peer.drop()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not (r.peer.connections >= 2 and r.peer.enabled):
        time.sleep(0.1)
    assert r.peer.connections >= 2, "host never reconnected"
    assert r.peer.enabled, "host reconnected but did not redefine and enable the reports"
    n = r.col.received
    assert r.peer.event(3101, START, TS)
    assert r.col.wait_for(n + 1)
    assert not r.col.ingestor.result.rejected
