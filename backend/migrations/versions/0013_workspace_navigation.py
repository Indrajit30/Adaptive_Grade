"""Assessment categories and non-destructive workspace removal.

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = depends_on = None


def upgrade():
    for table in ("courses", "assignments"):
        op.add_column(table, sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(
            table, sa.Column("revision", sa.Integer(), nullable=False, server_default="1")
        )
    with op.batch_alter_table("assignments") as batch:
        batch.add_column(
            sa.Column("kind", sa.String(20), nullable=False, server_default="assignment")
        )
        batch.create_check_constraint("kind", "kind IN ('assignment','exam')")
    op.execute(
        "UPDATE assignments SET kind='exam' "
        "WHERE lower(title) IN ('final exam','final_exam') "
        "OR lower(title) LIKE '% exam' OR lower(title) LIKE 'exam %'"
    )


def downgrade():
    with op.batch_alter_table("assignments") as batch:
        batch.drop_constraint("kind", type_="check")
        batch.drop_column("kind")
    for table in ("courses", "assignments"):
        op.drop_column(table, "revision")
        op.drop_column(table, "deleted_at")
