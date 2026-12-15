"""row-level security on the design-plane tables that lead to a tenant, and on `approval`

0001/0003 covered `project`, `agent_run` and the fab plane. `design`, `design_version`, `flow_run` and `approval` had no 
policies, so they were not granted to `wl_app`. Each is isolated through its parent chain, as in 0003:

    design -> project ; design_version -> design ; flow_run -> design_version
    approval -> agent_run

`design_version` is included because `flow_run` is scoped by a subquery on it: an unprotected `design_version` would make 
that subquery return every tenant's ids. A NULL foreign key matches nothing, so a row with no parent is invisible and 
cannot be written by the app role.

Policies carry USING and WITH CHECK (no cross-tenant inserts), RLS is FORCEd (the owner is subject too) and `wl_app` is 
granted DML on these tables. Not covered yet: `stage_run`, `artifact`, `ppa_metric`, `violation` (below `flow_run`), 
`agent_step`, `tool_call` and `eval_run`; they stay ungranted to `wl_app` until they get policies.

Revision ID: 0006
"""

from alembic import op

revision = "0006"
down_revision = "0005"

APP_ROLE = "wl_app"

# table -> (fk column, parent table); parent-first so each parent is protected before its child.
CHILDREN: dict[str, tuple[str, str]] = {
    "design": ("project_id", "project"),
    "design_version": ("design_id", "design"),
    "flow_run": ("design_version_id", "design_version"),
    "approval": ("agent_run_id", "agent_run"),
}


def policy_sql(table: str, fk: str, parent: str) -> str:
    pred = f"{fk} in (select id from {parent})"
    return f"create policy tenant_isolation on {table} using ({pred}) with check ({pred})"


def upgrade_sql() -> list[str]:
    stmts: list[str] = []
    for table, (fk, parent) in CHILDREN.items():
        stmts.append(f"alter table {table} enable row level security")
        stmts.append(policy_sql(table, fk, parent))
        stmts.append(f"alter table {table} force row level security")
        stmts.append(f"grant select, insert, update, delete on {table} to {APP_ROLE}")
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
