"""Persist pilot excursions to the `excursion` table (RLS from migrations 0003/0004).

Connects as `wl_app` (never the owner), refuses a connection that would bypass RLS, and binds the tenant per transaction. 
Insert-only: a stored excursion is never overwritten by a re-run, and a human decision is applied once, only to a row 
still `hypotheses_ready`. Works with any DB-API 2.0 connection exposing `.transaction()` (psycopg 3).
"""

import json
import os
from typing import Any
from uuid import UUID

from audit_events import Audit, approval, data_access
from fab_analytics.excursion import ExcursionRecord
from rls_guard import assert_rls_enforced, bind_tenant

URL_ENV = "WL_APP_PG_URL"


def connect(url: str | None = None) -> Any:
    import psycopg  # optional dependency: `pip install waferloop[data]`

    url = url or os.environ.get(URL_ENV)
    if not url:
        raise ValueError(f"set {URL_ENV} to the wl_app connection URL")
    conn = psycopg.connect(url, autocommit=True)  # conn.transaction() is then a real transaction
    try:
        assert_rls_enforced(conn)
    except Exception:
        conn.close()
        raise
    return conn


def persist_excursion(
    conn: Any,
    tenant_id: UUID,
    rec: ExcursionRecord,
    audit: Audit | None = None,
    actor: str = "system:fab_pilot",
    exist_ok: bool = False,
) -> None:
    """With `audit`, the insert is recorded inside the transaction: if the audit write fails the row is rolled back, so 
    there is no stored excursion without its record. `exist_ok` makes an already stored row a no-op (never an overwrite, 
    never a second audit event); `confirm --persist` uses it so a report analysed without `--persist` can still be 
    decided."""
    with conn.transaction():
        bind_tenant(conn, tenant_id)
        cur = conn.cursor()
        # fab_id is uuid5(tenant_id, "fab") in the pilot; the tenant row must already exist.
        cur.execute(
            "insert into fab(id, tenant_id, name) values (%s::uuid, %s::uuid, %s) "
            "on conflict (id) do nothing",
            (str(rec.fab_id), str(tenant_id), "pilot"),
        )
        cur.execute(
            "insert into excursion(id, fab_id, chart_id, detected_at, status, root_cause, "
            "confirmed_by) values (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s::jsonb, %s) "
            "on conflict (id) do nothing",
            (
                str(rec.id),
                str(rec.fab_id),
                str(rec.chart_id) if rec.chart_id else None,
                rec.detected_at,
                rec.status,
                json.dumps(rec.root_cause) if rec.root_cause is not None else None,
                rec.confirmed_by,
            ),
        )
        if cur.rowcount != 1:
            if exist_ok:
                return
            raise ValueError(f"excursion {rec.id} is already stored; not overwriting it")
        if audit is not None:
            data_access(
                audit,
                actor=actor,
                operation="insert",
                resource=f"excursion:{rec.id}",
                outcome="ok",
                tenant_id=str(tenant_id),
                detail={"fab_id": str(rec.fab_id), "status": rec.status},
            )


def persist_decision(
    conn: Any, tenant_id: UUID, rec: ExcursionRecord, audit: Audit | None = None
) -> None:
    """Store the outcome of `excursion.confirm` (confirmed or rejected) once.

    With `audit` the approval event is written inside the transaction, so a decision that cannot be recorded is not 
    stored."""
    if rec.status not in ("confirmed", "rejected") or not (rec.confirmed_by or "").strip():
        raise ValueError("only a decision made by a named human can be persisted")
    with conn.transaction():
        bind_tenant(conn, tenant_id)
        cur = conn.cursor()
        cur.execute(
            "update excursion set status = %s, root_cause = %s::jsonb, confirmed_by = %s "
            "where id = %s::uuid and status = 'hypotheses_ready'",
            (rec.status, json.dumps(rec.root_cause), rec.confirmed_by, str(rec.id)),
        )
        if cur.rowcount != 1:
            raise ValueError(f"excursion {rec.id} not found for this tenant or already decided")
        if audit is not None:
            approval(
                audit,
                actor=f"user:{(rec.confirmed_by or '').strip()}",
                kind="excursion",
                resource=f"excursion:{rec.id}",
                outcome=rec.status,
                tenant_id=str(tenant_id),
            )
