"""track_event.chamber: root-cause commonality needs chamber-level genealogy

Revision ID: 0002
"""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute("alter table track_event add column chamber text")


def downgrade() -> None:
    op.execute("alter table track_event drop column chamber")
