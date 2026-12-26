"""HSMS against tool-like peers: tool-defined layout, host-driven report setup, mutual TLS."""

import socket
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

pytest.importorskip("secsgem")
pytest.importorskip("cryptography")

from fab_ingest import MemorySink, ingest  # noqa: E402
from fab_ingest.dictionary import DataDictionary  # noqa: E402
from fab_ingest.gem import SecsMessage  # noqa: E402
from fab_ingest.hsms import HsmsCollector, HsmsEquipment, replay  # noqa: E402
from fab_ingest.sim import EQUIPMENT, TENANT_ID, equipment_ids, simulate_line  # noqa: E402
from fab_ingest.testpki import make_pki  # noqa: E402

TOPICS = ("mes.track", "eqp.events", "eqp.trace.raw")

# a tool that is NOT the demo convention: other CEIDs/RPTIDs/VIDs/TRIDs, clock last, extra field
VENDOR = DataDictionary.from_dict(
    {
        "variables": {
            "10": "lot_id", "11": "wafer_id", "12": "step", "13": "recipe_id",
            "14": "chamber", "15": "clock", "16": "operator",
        },
        "events": [
            {"ceid": 3101, "name": "ProcessStart", "role": "process_start", "rptid": 7001,
             "vids": [10, 11, 12, 13, 14, 15]},
            {"ceid": 3102, "name": "ProcessEnd", "role": "process_end", "rptid": 7002,
             "vids": [11, 14, 15]},
        ],
        "trace": {"501": "rf_power_W", "502": "pressure_mTorr"},
    }
)  # fmt: skip
_VENDOR_CEID = {1001: 3101, 1002: 3102}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _to_vendor(m: SecsMessage) -> SecsMessage:
    if (m.stream, m.function) != (6, 11):
        return m
    return replace(m, body={**m.body, "ceid": _VENDOR_CEID[m.body["ceid"]]})


@contextmanager
def _line(
    *,
    eq_dict=None,
    col_dict=None,
    eq_tls=None,
    col_tls=None,
    strict=False,
    setup=False,
    u4=False,
    start_timeout=20,  # a ceiling, not a delay: start() returns as soon as every tool is up
):
    ports = {n: _free_port() for n in EQUIPMENT}
    eqs = {
        n: HsmsEquipment(n, port=p, dictionary=eq_dict, tls=eq_tls, strict_reports=strict)
        for n, p in ports.items()
    }
    for e in eqs.values():
        e.start()
    sink = MemorySink()
    col = HsmsCollector(
        {n: ("127.0.0.1", p) for n, p in ports.items()},
        TENANT_ID,
        equipment_ids(),
        sink,
        default_dictionary=col_dict,
        tls=col_tls,
        setup_reports=setup,
        u4_ids=u4,
    )
    try:
        col.start(timeout=start_timeout)
        yield eqs, col, sink
    finally:
        for e in eqs.values():  # equipment first: see HsmsEquipment.stop
            e.stop(timeout=1.0)
        col.stop()


def _same_as_direct(eqs, col, sink, *, drop_ceid=False):
    out = simulate_line(n_lots=2, wafers_per_lot=2, seed=3)
    n = replay([_to_vendor(m) if drop_ceid else m for m in out.messages], eqs)
    assert col.wait_for(n), f"received {col.received}/{n}"
    assert not col.ingestor.result.rejected
    ref = MemorySink()
    ingest(out.messages, [], ref, TENANT_ID, equipment_ids())

    def norm(r: dict) -> list:
        return sorted((k, str(v)) for k, v in r.items() if not (drop_ceid and k == "ceid"))

    for topic in TOPICS:
        got = sorted(map(norm, sink.topics[topic]), key=str)
        want = sorted(map(norm, ref.topics[topic]), key=str)
        assert got == want, topic


def test_tool_defined_layout_decodes_like_the_demo_layout():
    with _line(eq_dict=VENDOR, col_dict=VENDOR) as (eqs, col, sink):
        _same_as_direct(eqs, col, sink, drop_ceid=True)
        assert {r["ceid"] for r in sink.topics["eqp.events"]} == {3101, 3102}


def test_demo_ceids_are_unknown_to_a_tool_with_its_own_layout():
    with _line(eq_dict=VENDOR, col_dict=VENDOR) as (eqs, _col, _sink):
        ts = datetime(2026, 11, 1, tzinfo=UTC)
        with pytest.raises(ValueError, match="unsupported CEID 1001"):
            eqs["ETCH-01"].send(SecsMessage(6, 11, "ETCH-01", ts, {"ceid": 1001}))


def test_host_defines_links_and_enables_reports_itself():
    with _line(strict=True, setup=True) as (eqs, col, sink):
        _same_as_direct(eqs, col, sink)


def test_u4_width_ids_set_reports_up_and_decode_the_same():
    with _line(strict=True, setup=True, u4=True) as (eqs, col, sink):
        _same_as_direct(eqs, col, sink)


@pytest.mark.parametrize("u4", [False, True])
def test_setup_messages_carry_ids_as_u4_only_when_asked(u4):
    col = HsmsCollector({}, TENANT_ID, equipment_ids(), MemorySink(), u4_ids=u4)
    wire = col.setup_wire("ETCH-01")
    assert list(wire) == ["S2F33 clear", "S2F33 define", "S2F35 link", "S2F37 enable"]
    for label in ("S2F33 define", "S2F35 link", "S2F37 enable"):
        assert (b"\xb1\x04" in wire[label]) is u4, label  # U4 item header: format 0xb1, 4 bytes
        if u4:  # no ID may fall back to the 1- or 2-byte unsigned types
            assert b"\xa5\x01" not in wire[label] and b"\xa9\x02" not in wire[label], label


def test_strict_tool_stays_silent_until_the_host_sets_reports_up():
    with _line(strict=True, setup=False) as (eqs, _col, _sink):
        ts = datetime(2026, 11, 1, tzinfo=UTC)
        m = SecsMessage(6, 11, "ETCH-01", ts, {"ceid": 1002, "wafer_id": "W", "chamber": "A"})
        with pytest.raises(RuntimeError, match="not enabled"):
            eqs["ETCH-01"].send(m)


def test_tool_refusing_the_report_definition_fails_start_loudly():
    narrow = DataDictionary.from_dict(
        {
            "variables": {k: v for k, v in VENDOR.variables.items() if k != 16},
            "events": [
                {"ceid": e.ceid, "name": e.name, "role": e.role, "rptid": e.rptid,
                 "vids": list(e.vids)}
                for e in VENDOR.events.values()
            ],
        }
    )  # fmt: skip
    # the tool knows only some VIDs; the host asks for one the tool does not have
    host = DataDictionary.from_dict(
        {
            "variables": {**VENDOR.variables, 99: "extra"},
            "events": [
                {"ceid": 3101, "name": "ProcessStart", "role": "process_start", "rptid": 7001,
                 "vids": [10, 11, 12, 13, 14, 15, 99]},
                {"ceid": 3102, "name": "ProcessEnd", "role": "process_end", "rptid": 7002,
                 "vids": [11, 14, 15]},
            ],
        }
    )  # fmt: skip
    with pytest.raises(ConnectionError, match="S2F33 define refused"):
        with _line(eq_dict=narrow, col_dict=host, setup=True):
            pass


def test_mutual_tls_roundtrip(tmp_path):
    pki = make_pki(tmp_path)
    with _line(eq_tls=pki["tool"], col_tls=pki["host"]) as (eqs, col, sink):
        _same_as_direct(eqs, col, sink)


@pytest.mark.parametrize("misses", [1, 3])
def test_host_recovers_when_the_tool_misses_select(misses):
    """secsgem race, forced: the tool gets Select.req before it has marked itself connected."""
    port = _free_port()
    eq = HsmsEquipment("T", port=port)
    state = eq._h.protocol.connection_state
    connect, delays = state.connect, [0.5] * misses

    def late_connect() -> None:
        if delays:
            time.sleep(delays.pop())
        connect()

    state.connect = late_connect
    eq.start()
    col = HsmsCollector({"T": ("127.0.0.1", port)}, TENANT_ID, {}, MemorySink())
    try:
        col.start(timeout=20)
        assert not delays
    finally:
        eq.stop(timeout=1.0)
        col.stop()


def test_stop_waits_for_a_reconnect_in_flight():
    """A session opened after stop() would retry forever and keep the process from exiting."""
    port = _free_port()
    eq = HsmsEquipment("T", port=port)
    eq.start()
    col = HsmsCollector({"T": ("127.0.0.1", port)}, TENANT_ID, {}, MemorySink())
    try:
        col.start(timeout=20)
        reopening, open_session = threading.Event(), col._open

        def slow_open(name):
            reopening.set()
            time.sleep(0.5)
            return open_session(name)

        col._open = slow_open
        col._lost.put(("T", col._handlers["T"]))  # as if the tool had dropped
        assert reopening.wait(5)
        col.stop()
        assert not col._supervisor.is_alive()
    finally:
        eq.stop(timeout=1.0)
        col.stop()


def test_tls_rejects_a_tool_from_an_untrusted_ca(tmp_path):
    good, rogue = make_pki(tmp_path), make_pki(tmp_path, "rogue")
    with pytest.raises(ConnectionError, match="TLS"):
        with _line(eq_tls=rogue["tool"], col_tls=good["host"], start_timeout=3):
            pass


def test_plaintext_to_a_non_loopback_tool_is_refused_unless_forced(tmp_path):
    ep = {"ETCH-01": ("10.20.30.40", 5000)}
    with pytest.raises(ValueError, match="plaintext HSMS"):
        HsmsCollector(ep, TENANT_ID, equipment_ids(), MemorySink())
    HsmsCollector(ep, TENANT_ID, equipment_ids(), MemorySink(), allow_insecure=True)
    HsmsCollector(ep, TENANT_ID, equipment_ids(), MemorySink(), tls=make_pki(tmp_path)["host"])


def test_gem_clock_formats_need_a_declared_offset():
    base = DataDictionary.default()
    with pytest.raises(ValueError, match="no offset"):
        base.parse_time("2026121109300050")
    ist = timezone(timedelta(hours=5, minutes=30))
    d = replace(base, tz=ist)
    assert d.parse_time("2026121109300050") == datetime(2026, 12, 11, 9, 30, 0, 500000, ist)
    assert d.parse_time("261211093000") == datetime(2026, 12, 11, 9, 30, tzinfo=ist)
    assert d.parse_time("2026-12-11T09:30:00+00:00") == datetime(2026, 12, 11, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize("onlack", [0, 2, 1])
def test_host_requests_online(onlack):
    port = _free_port()
    eq = HsmsEquipment("T", port=port)
    eq._h.register_stream_function(1, 17, lambda h, _m: h.stream_function(1, 18)(onlack))
    eq.start()
    col = HsmsCollector(
        {"T": ("127.0.0.1", port)}, TENANT_ID, {}, MemorySink(), request_online=True
    )
    try:
        if onlack == 1:
            with pytest.raises(ConnectionError, match="ONLACK=1"):
                col.start(timeout=8)
        else:
            col.start(timeout=8)
    finally:
        eq.stop(timeout=1.0)
        col.stop()
