"""row-level security on fab child tables

v0 (0001) covered `fab` only. Every other fab-plane table is isolated through its parent
chain. The subquery against the parent is itself filtered by the parent's policy, so a row is
visible only when its whole chain ends in a `fab` owned by the current tenant.

    equipment, process_step, lot, spc_chart, excursion -> fab
    wafer -> lot ; track_event, measurement, wafer_map -> wafer

Policies carry USING and WITH CHECK, so a tenant cannot insert a child row under another
tenant's parent. Table owners bypass RLS unless FORCE is set: the application must connect as
a non-owner role (the migration role is the owner).

Revision ID: 0003
"""

from alembic import op

revision = "0003"
down_revision = "0002"

# table -> (fk column, parent table)
CHILDREN: dict[str, tuple[str, str]] = {
    "equipment": ("fab_id", "fab"),
    "process_step": ("fab_id", "fab"),
    "lot": ("fab_id", "fab"),
    "spc_chart": ("fab_id", "fab"),
    "excursion": ("fab_id", "fab"),
    "wafer": ("lot_id", "lot"),
    "track_event": ("wafer_id", "wafer"),
    "measurement": ("wafer_id", "wafer"),
    "wafer_map": ("wafer_id", "wafer"),
}


def policy_sql(table: str, fk: str, parent: str) -> str:
    pred = f"{fk} in (select id from {parent})"
    return f"create policy tenant_isolation on {table} using ({pred}) with check ({pred})"


def upgrade() -> None:
    # 0001's policy on `fab` had no WITH CHECK; the USING clause is reused for writes by
    # default, so that is already enforced. Child policies are created parent-first.
    for table, (fk, parent) in CHILDREN.items():
        op.execute(f"alter table {table} enable row level security")
        op.execute(policy_sql(table, fk, parent))


def downgrade() -> None:
    for table in reversed(list(CHILDREN)):
        op.execute(f"drop policy tenant_isolation on {table}")
        op.execute(f"alter table {table} disable row level security")
