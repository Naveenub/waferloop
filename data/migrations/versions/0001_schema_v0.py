"""schema v0 + tenant RLS

Revision ID: 0001
"""

from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None

SQL = (Path(__file__).resolve().parents[2] / "schema_v0.sql").read_text()

# Tables carrying tenant_id directly. Child tables inherit isolation via their parents'
# policies in v1 (join-based policies); v0 enables RLS on the directly scoped ones.
TENANT_TABLES = ["project", "agent_run", "fab"]


def upgrade() -> None:
    op.execute(SQL)
    for t in TENANT_TABLES:
        op.execute(f"alter table {t} enable row level security")
        op.execute(
            f"create policy tenant_isolation on {t} "
            f"using (tenant_id = current_setting('app.tenant_id')::uuid)"
        )


def downgrade() -> None:
    raise NotImplementedError("v0 is forward-only; restore from backup")
