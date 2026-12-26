"""Persistence for the design graph: `agent_step` rows and Postgres-checkpointed LangGraph state.

Both are opt-in (`build_design_graph(recorder=..., checkpointer=...)`); without them the graph is unchanged. `agent_run`
is RLS-scoped, so every write binds the tenant (`data/rls_guard.py`) inside its own transaction.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

_NS = uuid.UUID("6f1d3c0e-5b7a-4c1e-9a52-0f6d6b1e7a10")
_SCALARS = (str, int, float, bool, type(None))


def agent_run_id(run_key: str) -> uuid.UUID:
    """Same run key -> same agent_run row, so a Temporal retry appends to its own run."""
    return uuid.uuid5(_NS, run_key)


def _summary(update: dict[str, Any]) -> dict[str, Any]:
    """Short scalars only: sources, netlists and testbenches stay in the work dir, not in the table."""
    return {k: v for k, v in update.items() if isinstance(v, _SCALARS)} | {"keys": sorted(update)}


class PgStepSink:
    """Writes one `agent_step` row per graph node (kind `node`, role = node name)."""

    def __init__(self, conn: Any, tenant_id: uuid.UUID, run_key: str, goal: str = "design") -> None:
        self.conn, self.tenant, self.run_id = conn, tenant_id, agent_run_id(run_key)
        with self._tx():
            conn.execute(
                "insert into agent_run(id, tenant_id, workflow_id, goal, status, started_at) "
                "values (%s, %s, %s, %s, 'running', now()) on conflict (id) do nothing",
                (self.run_id, tenant_id, run_key, goal),
            )
            row = conn.execute(
                "select coalesce(max(seq), 0) from agent_step where agent_run_id = %s",
                (self.run_id,),
            ).fetchone()
        self.seq = row[0]

    def _tx(self) -> Any:
        from contextlib import contextmanager

        from data.rls_guard import bind_tenant

        @contextmanager
        def tx() -> Any:
            with self.conn.transaction():
                bind_tenant(self.conn, self.tenant)
                yield

        return tx()

    def step(self, node: str, update: dict[str, Any]) -> None:
        self.seq += 1
        with self._tx():
            self.conn.execute(
                "insert into agent_step(agent_run_id, seq, role, kind, content) "
                "values (%s, %s, %s, 'node', %s::jsonb)",
                (self.run_id, self.seq, node, json.dumps(_summary(update), default=str)),
            )

    def finish(self, status: str) -> None:
        with self._tx():
            self.conn.execute(
                "update agent_run set status = %s, finished_at = now() where id = %s",
                (status, self.run_id),
            )


def recorded(name: str, fn: Callable[[Any], dict], sink: Any) -> Callable[[Any], dict]:
    def node(state: Any) -> dict:
        update = fn(state)
        sink.step(name, update)
        return update

    return node


def pg_checkpointer(conn: Any) -> Any:
    """LangGraph `PostgresSaver` on an autocommit psycopg connection. Migration 0007 owns the tables (no `setup()`)."""
    from langgraph.checkpoint.postgres import PostgresSaver

    return PostgresSaver(conn)


def pg_persist(
    url: str, tenant_id: str
) -> tuple[Callable[[str], tuple[Any, Any]], Callable[[], None]]:
    """(persist, close) for `PipelineRunner.persist`: step sink + checkpointer per run key, on the `wl_app` URL."""
    import psycopg
    from psycopg.rows import dict_row

    tid = uuid.UUID(tenant_id)
    steps = psycopg.connect(url, autocommit=True)
    ckpt = psycopg.connect(
        url, autocommit=True, row_factory=dict_row
    )  # PostgresSaver requires both
    # The saver issues its own statements, so bind for the whole session: this connection serves one tenant.
    ckpt.execute("select set_config('app.tenant_id', %s, false)", (str(tid),))

    def persist(run_key: str) -> tuple[Any, Any]:
        return PgStepSink(steps, tid, run_key), pg_checkpointer(ckpt)

    def close() -> None:
        steps.close()
        ckpt.close()

    return persist, close
