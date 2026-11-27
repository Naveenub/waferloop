"""ClickHouse writer for `sensor_trace` (data/clickhouse_v0.sql). A `Sink` for `Ingestor`/`ingest`.

Only `eqp.trace.raw` goes to ClickHouse; other topics are counted and ignored (Postgres/Kafka own
them). Rows are batched. A failed insert is retried with backoff and, if it still fails, the rows
are parked in `dead_letter` and the error recorded: nothing is silently dropped, and nothing raises
into the ingest loop. Call `raise_if_failed()` (or use the context manager) to surface it.

Delivery is at-least-once: a retry after an ambiguous failure can duplicate rows. Analytics that
cannot tolerate that should dedupe on (equipment_id, chamber, param, ts).

Tenant isolation: `read_trace` always filters on tenant_id. For defence in depth in the database,
`tenant_policy_sql` emits a per-tenant read-only user plus row policy. Run `test_clickhouse_live.py`
(set WL_CH_LIVE_URL) to check both against a real server before trusting them.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

TRACE_TOPIC = "eqp.trace.raw"
COLUMNS = ["equipment_id", "chamber", "param", "ts", "value", "tenant_id"]
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


class ClickHouseWriteError(RuntimeError):
    pass


def connect(
    host: str = "localhost", port: int = 8123, user: str = "default", password: str = "",
    database: str = "default",
) -> Any:  # fmt: skip
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=host, port=port, username=user, password=password, database=database
    )


def _row(rec: dict) -> list:
    ts = datetime.fromisoformat(rec["ts"]) if isinstance(rec["ts"], str) else rec["ts"]
    if ts.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return [
        UUID(str(rec["equipment_id"])), str(rec["chamber"]), str(rec["param"]), ts,
        float(rec["value"]), UUID(str(rec["tenant_id"])),
    ]  # fmt: skip


class ClickHouseSink:
    def __init__(
        self,
        client: Any,
        table: str = "sensor_trace",
        batch_size: int = 10_000,
        max_retries: int = 3,
        backoff_s: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not _IDENT.match(table):
            raise ValueError("bad table name")
        self.client, self.table = client, table
        self.batch_size, self.max_retries, self.backoff_s, self._sleep = (
            batch_size, max_retries, backoff_s, sleep,
        )  # fmt: skip
        self._buf: list[list] = []
        self._lock = threading.Lock()
        self.written = 0
        self.skipped: dict[str, int] = {}
        self.dead_letter: list[list] = []
        self.errors: list[str] = []

    def publish(self, topic: str, record: dict) -> None:
        if topic != TRACE_TOPIC:
            with self._lock:
                self.skipped[topic] = self.skipped.get(topic, 0) + 1
            return
        row = _row(record)  # bad records raise ValueError/KeyError -> Ingestor dead-letters them
        with self._lock:
            self._buf.append(row)
            full = len(self._buf) >= self.batch_size
        if full:
            self.flush()

    def flush(self) -> int:
        with self._lock:
            batch, self._buf = self._buf, []
        if not batch:
            return 0
        for attempt in range(self.max_retries + 1):
            try:
                self.client.insert(self.table, batch, column_names=COLUMNS)
                with self._lock:
                    self.written += len(batch)
                return len(batch)
            except Exception as e:  # noqa: BLE001 - driver errors vary; all are retried the same
                if attempt == self.max_retries:
                    with self._lock:
                        self.dead_letter.extend(batch)
                        self.errors.append(f"{type(e).__name__}: {str(e)[:200]}")
                    return 0
                self._sleep(self.backoff_s * 2**attempt)
        return 0  # pragma: no cover

    def retry_dead_letter(self) -> int:
        with self._lock:
            rows, self.dead_letter = self.dead_letter, []
            self._buf = rows + self._buf
        return self.flush()

    def raise_if_failed(self) -> None:
        if self.dead_letter:
            raise ClickHouseWriteError(
                f"{len(self.dead_letter)} rows not written; last error: {self.errors[-1]}"
            )

    def __enter__(self) -> ClickHouseSink:
        return self

    def __exit__(self, exc_type: object, *_: object) -> None:
        self.flush()
        if exc_type is None:
            self.raise_if_failed()


def read_trace(
    client: Any, tenant_id: UUID, equipment_id: UUID, param: str, t0: datetime, t1: datetime,
    table: str = "sensor_trace",
) -> list[tuple[datetime, float]]:  # fmt: skip
    """Time-ordered (ts, value) for one tool and parameter. The tenant filter is not optional."""
    if not _IDENT.match(table):
        raise ValueError("bad table name")
    res = client.query(
        f"select ts, value from {table} "
        "where tenant_id = {tenant:UUID} and equipment_id = {eq:UUID} and param = {param:String} "
        "and ts >= {t0:DateTime64(3)} and ts < {t1:DateTime64(3)} order by ts",
        parameters={
            "tenant": str(tenant_id), "eq": str(equipment_id), "param": param, "t0": t0, "t1": t1,
        },
    )  # fmt: skip
    return [(r[0], float(r[1])) for r in res.result_rows]


def tenant_policy_sql(
    tenant_id: UUID, user: str, table: str = "sensor_trace", password: str = "<set-from-openbao>"
) -> list[str]:
    """DDL for a read-only ClickHouse user pinned to one tenant by a row policy."""
    if not _IDENT.match(user) or not _IDENT.match(table):
        raise ValueError("bad identifier")
    if "'" in password or "\\" in password:
        raise ValueError("password may not contain quotes or backslashes")
    tid = str(UUID(str(tenant_id)))  # canonical form; rejects anything that is not a UUID
    return [
        f"CREATE USER IF NOT EXISTS {user} IDENTIFIED WITH sha256_password BY '{password}'",
        f"GRANT SELECT ON {table} TO {user}",
        f"CREATE ROW POLICY IF NOT EXISTS rls_{user} ON {table} "
        f"FOR SELECT USING tenant_id = toUUID('{tid}') TO {user}",
    ]
