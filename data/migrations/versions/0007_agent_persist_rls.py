"""row-level security and `wl_app` access for the design graph's step log and LangGraph checkpoints

`agents/graphs/persist.py` connects as `wl_app`, which had no grant on `agent_step` and may not create the checkpoint
tables, so both writes failed with "permission denied".

`agent_step` is isolated through `agent_run`, as in 0006. The checkpoint tables are created here, by the owner: they are
LangGraph's `PostgresSaver` schema (langgraph-checkpoint-postgres, migration versions 0-9; `data/test_fab_rls.py` fails if
the installed library has a different count) plus a `tenant_id` column that defaults to the bound tenant. The state holds
design sources, so they get the same forced RLS. The application must not call `PostgresSaver.setup()`.

Revision ID: 0007
"""

from alembic import op

revision = "0007"
down_revision = "0006"

APP_ROLE = "wl_app"
TENANT = "current_setting('app.tenant_id')::uuid"
CHECKPOINT_TABLES = ["checkpoints", "checkpoint_blobs", "checkpoint_writes"]
SAVER_VERSIONS = 10

SAVER_SQL = [
    "create table if not exists checkpoint_migrations (v integer primary key)",
    "create table if not exists checkpoints (thread_id text not null, checkpoint_ns text not null default '', "
    "checkpoint_id text not null, parent_checkpoint_id text, type text, checkpoint jsonb not null, "
    "metadata jsonb not null default '{}', primary key (thread_id, checkpoint_ns, checkpoint_id))",
    "create table if not exists checkpoint_blobs (thread_id text not null, checkpoint_ns text not null default '', "
    "channel text not null, version text not null, type text not null, blob bytea, "
    "primary key (thread_id, checkpoint_ns, channel, version))",
    "create table if not exists checkpoint_writes (thread_id text not null, checkpoint_ns text not null default '', "
    "checkpoint_id text not null, task_id text not null, idx integer not null, channel text not null, type text, "
    "blob bytea not null, task_path text not null default '', "
    "primary key (thread_id, checkpoint_ns, checkpoint_id, task_id, idx))",
    *(f"create index if not exists {t}_thread_id_idx on {t}(thread_id)" for t in CHECKPOINT_TABLES),
    f"insert into checkpoint_migrations(v) select generate_series(0, {SAVER_VERSIONS - 1}) on conflict do nothing",
]


def _isolate(table: str, predicate: str) -> list[str]:
    return [
        f"alter table {table} enable row level security",
        f"create policy tenant_isolation on {table} using ({predicate}) with check ({predicate})",
        f"alter table {table} force row level security",
        f"grant select, insert, update, delete on {table} to {APP_ROLE}",
    ]


def upgrade_sql() -> list[str]:
    stmts = [*SAVER_SQL, *_isolate("agent_step", "agent_run_id in (select id from agent_run)")]
    for t in CHECKPOINT_TABLES:
        # Two steps: a default given with ADD COLUMN is evaluated at once, and no tenant is bound during a migration.
        stmts.append(f"alter table {t} add column tenant_id uuid not null")
        stmts.append(f"alter table {t} alter column tenant_id set default {TENANT}")
        stmts += _isolate(t, f"tenant_id = {TENANT}")
    return stmts


def upgrade() -> None:
    for s in upgrade_sql():
        op.execute(s)


def downgrade() -> None:
    for table in ["agent_step", *CHECKPOINT_TABLES]:
        op.execute(f"revoke all on {table} from {APP_ROLE}")
        op.execute(f"alter table {table} no force row level security")
        op.execute(f"drop policy tenant_isolation on {table}")
        op.execute(f"alter table {table} disable row level security")
    for table in CHECKPOINT_TABLES:
        op.execute(f"alter table {table} drop column tenant_id")
