"""ClickHouse DDL check on the embedded engine (chdb, `pip install chdb`).

chdb cannot run CREATE USER / ROW POLICY, so the per-tenant policy is still covered only by
test_clickhouse_live.py against a server. This verifies what chdb can: the table DDL compiles,
partitioning and sort key are as specified, and the tenant predicate used by the row policy
selects exactly one tenant's rows.
"""

import uuid
from pathlib import Path

import pytest

chdb_session = pytest.importorskip("chdb.session")
DDL = (Path(__file__).parents[3] / "data" / "clickhouse_v0.sql").read_text()


def test_ddl_and_tenant_predicate():
    s = chdb_session.Session()
    s.query(DDL)
    a, b, eq = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for tenant, n in ((a, 30), (b, 20)):
        s.query(
            f"insert into sensor_trace select '{eq}','A','rf',"
            f"toDateTime64('2026-11-01 00:00:00',3)+number,number,'{tenant}' from numbers({n})"
        )
    meta = str(
        s.query(
            "select partition_key, sorting_key from system.tables "
            "where name='sensor_trace' format TSV"
        )
    ).strip()
    assert meta == "toYYYYMM(ts)\tequipment_id, param, ts"
    # the predicate tenant_policy_sql() puts in the row policy
    got = str(s.query(f"select count() from sensor_trace where tenant_id = toUUID('{a}')")).strip()
    assert got == "30"
