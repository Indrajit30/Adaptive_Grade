"""Editable display labels separate from immutable paper history.

Revision ID: 0015
Revises: 0014
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = depends_on = None


def upgrade():
    from backend.app.models import PaperLabel

    PaperLabel.__table__.create(op.get_bind())


def downgrade():
    op.drop_table("paper_labels")
