import socket
from datetime import UTC, datetime

import pytest

pytest.importorskip("secsgem")

from fab_ingest import MemorySink, ingest  # noqa: E402
from fab_ingest.gem import SecsMessage  # noqa: E402
from fab_ingest.hsms import HsmsCollector, HsmsEquipment, replay  # noqa: E402
from fab_ingest.sim import EQUIPMENT, TENANT_ID, equipment_ids, simulate_line  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def line():
    ports = {n: _free_port() for n in EQUIPMENT}
    eqs = {n: HsmsEquipment(n, port=p) for n, p in ports.items()}
    for e in eqs.values():
        e.start()
    sink = MemorySink()
    col = HsmsCollector(
        {n: ("127.0.0.1", p) for n, p in ports.items()}, TENANT_ID, equipment_ids(), sink
    )
    col.start()
    yield eqs, col, sink
    for e in eqs.values():  # equipment first: see HsmsEquipment.stop
        e.stop()
    col.stop()


def _key(r: dict):
    return sorted(r.items(), key=lambda kv: kv[0])


def test_hsms_roundtrip_matches_direct_decode(line):
    eqs, col, sink = line
    out = simulate_line(n_lots=2, wafers_per_lot=2, seed=3)
    n = replay(out.messages, eqs)
    assert col.wait_for(n), f"received {col.received}/{n}"
    assert not col.ingestor.result.rejected

    ref = MemorySink()
    ingest(out.messages, [], ref, TENANT_ID, equipment_ids())
    for topic in ("mes.track", "eqp.events", "eqp.trace.raw"):
        got = sorted(map(_key, sink.topics[topic]), key=str)
        want = sorted(map(_key, ref.topics[topic]), key=str)
        assert got == want, topic


def test_malformed_wire_data_is_dead_lettered_not_ingested(line):
    eqs, col, sink = line
    ts = datetime(2026, 11, 1, tzinfo=UTC)
    # naive timestamp is not a valid clock; unknown trace param has no TRID, so it never leaves
    eq = eqs["ETCH-01"]._h
    eq.send_and_waitfor_response(
        eq.stream_function(6, 11)(
            {"DATAID": 1, "CEID": 1002, "RPT": [{"RPTID": 1002, "V": ["not-a-time", "W1", "A"]}]}
        )
    )
    eq.send_and_waitfor_response(
        eq.stream_function(6, 11)(
            {"DATAID": 1, "CEID": 1002, "RPT": [{"RPTID": 1002, "V": [ts.isoformat()]}]}  # short
        )
    )
    assert col.wait_for(2)
    reasons = [r for _, r in col.ingestor.result.rejected]
    assert len(reasons) == 2 and not sink.topics["mes.track"]
    with pytest.raises(ValueError):
        eqs["ETCH-01"].send(
            SecsMessage(6, 1, "ETCH-01", ts, {"chamber": "A", "param": "nope", "value": 1})
        )
    with pytest.raises(ValueError):
        eqs["ETCH-01"].send(SecsMessage(1, 1, "ETCH-01", ts, {}))
