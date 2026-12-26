"""row-level security and `wl_app` access for the flow result tables; per-stage metrics

0006 stopped at `flow_run`. The tables below it get the same parent-chain isolation so the design worker can write them:

    stage_run -> flow_run ; artifact -> stage_run ; ppa_metric -> flow_run ; violation -> stage_run

`stage_run` also gains `config_hash` and `metrics`, so `ppa_metric` can be taken from the best trial even when the trial
and the end of the run happen in different activities.

Revision ID: 0008
"""

from alembic import op

revision = "0008"
down_revision = "0007"

APP_ROLE = "wl_app"

# table -> (fk column, parent table); parent-first.
CHILDREN: dict[str, tuple[str, str]] = {
    "stage_run": ("flow_run_id", "flow_run"),
    "artifact": ("stage_run_id", "stage_run"),
    "ppa_metric": ("flow_run_id", "flow_run"),
    "violation": ("stage_run_id", "stage_run"),
}
COLUMNS = ("config_hash text", "metrics jsonb")


def upgrade_sql() -> list[str]:
    stmts = [f"alter table stage_run add column {c}" for c in COLUMNS]
    for table, (fk, parent) in CHILDREN.items():
        pred = f"{fk} in (select id from {parent})"
        stmts += [
            f"alter table {table} enable row level security",
            f"create policy tenant_isolation on {table} using ({pred}) with check ({pred})",
            f"alter table {table} force row level security",
            f"grant select, insert, update, delete on {table} to {APP_ROLE}",
        ]
    return stmts


def upgrade() -> None:
    for s in upgrade_sql():
        op.execute(s)


def downgrade() -> None:
    for table in reversed(list(CHILDREN)):
        op.execute(f"revoke all on {table} from {APP_ROLE}")
        op.execute(f"alter table {table} no force row level security")
        op.execute(f"drop policy tenant_isolation on {table}")
        op.execute(f"alter table {table} disable row level security")
    for c in COLUMNS:
        op.execute(f"alter table stage_run drop column {c.split()[0]}")
