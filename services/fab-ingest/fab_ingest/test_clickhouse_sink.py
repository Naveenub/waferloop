from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from fab_ingest import MemorySink, ingest
from fab_ingest.clickhouse_sink import (
    COLUMNS,
    ClickHouseSink,
    ClickHouseWriteError,
    read_trace,
    tenant_policy_sql,
)
from fab_ingest.pipeline import Ingestor
from fab_ingest.sim import TENANT_ID, equipment_ids, simulate_line

T0 = datetime(2026, 11, 1, tzinfo=UTC)


class FakeClient:
    def __init__(self, fail_times=0):
        self.inserts, self.fail_times, self.queries = [], fail_times, []

    def insert(self, table, data, column_names):
        if self.fail_times:
            self.fail_times -= 1
            raise ConnectionError("clickhouse down")
        self.inserts.append((table, list(data), column_names))

    def query(self, sql, parameters):
        self.queries.append((sql, parameters))

        class R:
            result_rows = [(T0, 1.5), (T0 + timedelta(seconds=1), 2.5)]

        return R()


def _rec(i=0, **kw):
    r = {
        "topic": "eqp.trace.raw", "tenant_id": str(TENANT_ID),
        "equipment_id": "00000000-0000-0000-0000-000000000001", "chamber": "A",
        "param": "rf_power", "ts": (T0 + timedelta(seconds=i)).isoformat(), "value": 500.0 + i,
    }  # fmt: skip
    return {**r, **kw}


def test_only_trace_topic_is_written_in_batches_with_typed_rows():
    c = FakeClient()
    s = ClickHouseSink(c, batch_size=3)
    for i in range(7):
        s.publish("eqp.trace.raw", _rec(i))
    s.publish("mes.track", {"x": 1})
    assert [len(b[1]) for b in c.inserts] == [3, 3]  # two full batches so far
    assert s.flush() == 1 and s.written == 7 and s.skipped == {"mes.track": 1}
    table, rows, cols = c.inserts[0]
    assert table == "sensor_trace" and cols == COLUMNS
    eq, chamber, param, ts, value, tenant = rows[0]
    assert isinstance(eq, UUID) and isinstance(tenant, UUID) and ts.tzinfo and value == 500.0


def test_failed_insert_is_retried_then_dead_lettered_not_dropped():
    sleeps = []
    c = FakeClient(fail_times=2)
    s = ClickHouseSink(c, batch_size=100, max_retries=3, backoff_s=1, sleep=sleeps.append)
    s.publish("eqp.trace.raw", _rec())
    assert s.flush() == 1 and sleeps == [1, 2]  # recovered on the third try

    c = FakeClient(fail_times=99)
    s = ClickHouseSink(c, max_retries=1, sleep=lambda _: None)
    s.publish("eqp.trace.raw", _rec())
    assert s.flush() == 0 and len(s.dead_letter) == 1 and "ConnectionError" in s.errors[0]
    with pytest.raises(ClickHouseWriteError):
        s.raise_if_failed()
    c.fail_times = 0
    assert s.retry_dead_letter() == 1 and not s.dead_letter and s.written == 1


def test_context_manager_flushes_and_surfaces_failure():
    c = FakeClient()
    with ClickHouseSink(c) as s:
        s.publish("eqp.trace.raw", _rec())
    assert c.inserts and s.written == 1
    with (
        pytest.raises(ClickHouseWriteError),
        ClickHouseSink(FakeClient(fail_times=99), max_retries=0) as s2,
    ):
        s2.publish("eqp.trace.raw", _rec())


def test_bad_records_are_rejected_at_the_edge_by_the_ingestor_path():
    s = ClickHouseSink(FakeClient())
    with pytest.raises(ValueError):
        s.publish("eqp.trace.raw", _rec(ts="2026-11-01T00:00:00"))  # naive timestamp
    with pytest.raises(KeyError):
        s.publish("eqp.trace.raw", {"topic": "eqp.trace.raw"})
    with pytest.raises(ValueError):
        ClickHouseSink(FakeClient(), table="t; drop table x")


def test_full_simulated_line_lands_same_trace_rows_as_the_memory_sink():
    out = simulate_line(6, 3, seed=5)
    mem, c = MemorySink(), FakeClient()
    ids = equipment_ids()
    ingest(out.messages, out.measurements, mem, TENANT_ID, ids)
    with ClickHouseSink(c, batch_size=500) as ch:
        ing = Ingestor(TENANT_ID, ids, ch)
        for m in out.messages:
            ing.feed(m)
        assert not ing.result.rejected
    n = sum(len(b[1]) for b in c.inserts)
    assert n == len(mem.topics["eqp.trace.raw"]) > 0 and ch.skipped["mes.track"] > 0


def test_read_trace_is_parameterised_and_tenant_filtered():
    c = FakeClient()
    eq = UUID("00000000-0000-0000-0000-000000000001")
    rows = read_trace(c, TENANT_ID, eq, "rf'power", T0, T0 + timedelta(hours=1))
    sql, params = c.queries[0]
    assert "tenant_id = {tenant:UUID}" in sql and "rf'power" not in sql
    assert params["tenant"] == str(TENANT_ID) and rows[0] == (T0, 1.5)


def test_tenant_policy_sql_validates_inputs():
    stmts = tenant_policy_sql(TENANT_ID, "wl_reader_fab1")
    assert any("ROW POLICY" in s and str(TENANT_ID) in s for s in stmts)
    with pytest.raises(ValueError):
        tenant_policy_sql(TENANT_ID, "x; drop user y")
    with pytest.raises(ValueError):
        tenant_policy_sql("not-a-uuid", "wl_reader")  # type: ignore[arg-type]
