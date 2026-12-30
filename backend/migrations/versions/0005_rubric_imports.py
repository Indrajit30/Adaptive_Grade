"""Immutable marking-scheme PDF sources.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.create_table(
        "rubric_imports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(120), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("extraction", json_type, nullable=False),
        sa.Column("proposal", json_type, nullable=False),
        sa.UniqueConstraint("tenant_id", "id"),
        sa.UniqueConstraint("tenant_id", "assignment_id", "idempotency_key"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "assignment_id"], ["assignments.tenant_id", "assignments.id"]
        ),
        sa.ForeignKeyConstraint(["tenant_id", "file_id"], ["files.tenant_id", "files.id"]),
    )
    op.create_index("ix_rubric_imports_tenant_id", "rubric_imports", ["tenant_id"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION ag_rubric_import_guard() RETURNS trigger
          LANGUAGE plpgsql AS $$ BEGIN
          RAISE EXCEPTION 'Marking-scheme sources are immutable' USING ERRCODE='23514'; END; $$""")
        op.execute(
            "CREATE TRIGGER ag_rubric_import_guard BEFORE UPDATE OR DELETE ON rubric_imports "
            "FOR EACH ROW EXECUTE FUNCTION ag_rubric_import_guard()"
        )
    else:
        for action in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER ag_rubric_import_{action.lower()} BEFORE {action} "
                "ON rubric_imports "
                "BEGIN SELECT RAISE(ABORT, 'Marking-scheme sources are immutable'); END"
            )


def downgrade():
    op.drop_table("rubric_imports")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION ag_rubric_import_guard()")
