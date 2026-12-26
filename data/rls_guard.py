"""Startup guard and tenant binding for the application's Postgres connection.

RLS protects nothing if the connection is a superuser, has BYPASSRLS, or owns the tables without FORCE.
`assert_rls_enforced(conn)` refuses such a connection before the app serves a request. Works with any DB-API 2.0 connection
(psycopg). The caller must run it once per connection pool at startup, and call `bind_tenant` at the start of every
transaction.

    conn = psycopg.connect(os.environ["WL_APP_PG_URL"])   # the wl_app role, never the owner
    assert_rls_enforced(conn)
    with conn.transaction():
        bind_tenant(conn, tenant_id)
        ...
"""

from __future__ import annotations

import uuid
from typing import Any

# Keep in step with migrations 0001/0003/0004/0006/0007/0008 (a test enforces this).
RLS_TABLES = (
    "project",
    "agent_run",
    "fab",
    "equipment",
    "process_step",
    "lot",
    "spc_chart",
    "excursion",
    "wafer",
    "track_event",
    "measurement",
    "wafer_map",
    "design",
    "design_version",
    "flow_run",
    "approval",
    "agent_step",
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "stage_run",
    "artifact",
    "ppa_metric",
    "violation",
)

_ROLE_SQL = "select rolsuper, rolbypassrls, current_user from pg_roles where rolname = current_user"
_TABLE_SQL = """
select c.relname, c.relrowsecurity, c.relforcerowsecurity,
       pg_has_role(current_user, c.relowner, 'USAGE') as owner_like
from pg_class c join pg_namespace n on n.oid = c.relnamespace
where n.nspname = current_schema() and c.relkind = 'r' and c.relname = any(%s)
"""


class RlsNotEnforced(RuntimeError):
    """The connection would bypass row-level security."""


def rls_problems(conn: Any, tables: tuple[str, ...] = RLS_TABLES) -> list[str]:
    cur = conn.cursor()
    cur.execute(_ROLE_SQL)
    row = cur.fetchone()
    if row is None:
        return ["cannot read the connected role from pg_roles"]
    is_super, bypass, user = row
    problems: list[str] = []
    if is_super:
        problems.append(f"role {user} is a superuser: RLS does not apply")
    if bypass:
        problems.append(f"role {user} has BYPASSRLS: RLS does not apply")
    cur.execute(_TABLE_SQL, (list(tables),))
    seen = set()
    for name, enabled, forced, owner_like in cur.fetchall():
        seen.add(name)
        if not enabled:
            problems.append(f"{name}: row level security is not enabled")
        elif owner_like and not forced:
            problems.append(f"{name}: {user} owns it (or inherits its owner) and FORCE is not set")
    problems += [f"{t}: table not found (migrations not applied?)" for t in tables if t not in seen]
    return problems


def assert_rls_enforced(conn: Any, tables: tuple[str, ...] = RLS_TABLES) -> None:
    if problems := rls_problems(conn, tables):
        raise RlsNotEnforced("; ".join(problems))


def bind_tenant(conn: Any, tenant_id: str | uuid.UUID) -> None:
    """Set app.tenant_id for the current transaction only (set_config(..., is_local => true))."""
    tid = str(uuid.UUID(str(tenant_id)))  # rejects anything that is not a UUID
    conn.cursor().execute("select set_config('app.tenant_id', %s, true)", (tid,))
