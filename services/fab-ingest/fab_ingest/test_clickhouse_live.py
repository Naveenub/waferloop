"""Live ClickHouse check: the sink writes real rows and a tenant's user sees only its own.

Skipped unless WL_CH_LIVE_URL is set (admin URL with access management, e.g.
http://default:pw@localhost:8123). Start a server with:
    docker run -d --name ch -p 8123:8123 -e CLICKHOUSE_USER=admin -e CLICKHOUSE_PASSWORD=adminpw \\
      -e CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1 clickhouse/clickhouse-server:25.8
    WL_CH_LIVE_URL=http://admin:adminpw@localhost:8123 pytest services/fab-ingest -k live
"""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

import pytest

URL = os.environ.get("WL_CH_LIVE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set WL_CH_LIVE_URL to run against ClickHouse")

DDL = Path(__file__).parents[3] / "data" / "clickhouse_v0.sql"
T0 = datetime(2026, 11, 1, tzinfo=UTC)


def _client(user=None, password=None):
    import clickhouse_connect

    u = urlparse(URL)
    return clickhouse_connect.get_client(
        host=u.hostname, port=u.port or 8123, username=user or u.username,
        password=password if password is not None else (u.password or ""),
    )  # fmt: skip


def _rec(tenant: UUID, eq: UUID, i: int) -> dict:
    return {
        "tenant_id": str(tenant), "equipment_id": str(eq), "chamber": "A", "param": "rf",
        "ts": (T0 + timedelta(seconds=i)).isoformat(), "value": float(i),
    }  # fmt: skip


def test_sink_writes_and_tenant_users_are_isolated():
    from fab_ingest.clickhouse_sink import ClickHouseSink, read_trace, tenant_policy_sql

    suffix = uuid4().hex[:8]
    table = f"sensor_trace_{suffix}"
    a, b = uuid4(), uuid4()
    ua, ub = f"wl_a_{suffix}", f"wl_b_{suffix}"
    admin = _client()
    admin.command(DDL.read_text().replace("sensor_trace", table).strip().rstrip(";"))
    try:
        eq = uuid4()
        with ClickHouseSink(admin, table=table) as sink:
            for i in range(30):
                sink.publish("eqp.trace.raw", _rec(a, eq, i))
            for i in range(20):
                sink.publish("eqp.trace.raw", _rec(b, eq, i))
        assert admin.query(f"select count() from {table}").result_rows[0][0] == 50

        for tenant, user in ((a, ua), (b, ub)):
            for stmt in tenant_policy_sql(tenant, user, table, password="pw_" + suffix):
                admin.command(stmt)

        ca, cb = _client(ua, "pw_" + suffix), _client(ub, "pw_" + suffix)
        assert ca.query(f"select count() from {table}").result_rows[0][0] == 30
        assert cb.query(f"select count() from {table}").result_rows[0][0] == 20
        # even asking for the other tenant explicitly returns nothing
        assert (
            ca.query(f"select count() from {table} where tenant_id = '{b}'").result_rows[0][0] == 0
        )
        assert read_trace(ca, b, eq, "rf", T0, T0 + timedelta(hours=1), table) == []
        assert len(read_trace(ca, a, eq, "rf", T0, T0 + timedelta(hours=1), table)) == 30
        with pytest.raises(Exception):  # noqa: B017 - read-only user must not write
            ca.command(f"insert into {table} select * from {table} limit 1")
    finally:
        for u in (ua, ub):
            admin.command(f"DROP USER IF EXISTS {u}")
            admin.command(f"DROP ROW POLICY IF EXISTS rls_{u} ON {table}")
        admin.command(f"DROP TABLE IF EXISTS {table}")
