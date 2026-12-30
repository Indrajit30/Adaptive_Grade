"""Durable AI rubric drafts sharing the provider budget ledger.

Revision ID: 0006
Revises: 0005
"""

import importlib

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "rubric_ai_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("import_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(120), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("spend_cap_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("proposal", sa.JSON().with_variant(postgresql.JSONB(), "postgresql")),
        sa.Column("error_code", sa.String(80)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("tenant_id", "id"),
        sa.UniqueConstraint("tenant_id", "import_id", "idempotency_key"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id"], ["rubric_imports.tenant_id", "rubric_imports.id"]
        ),
        sa.ForeignKeyConstraint(["tenant_id", "requested_by"], ["users.tenant_id", "users.id"]),
        sa.CheckConstraint("status IN ('STARTED','COMPLETED','FAILED')", name="status"),
        sa.CheckConstraint("spend_cap_usd > 0", name="positive_cap"),
    )
    op.create_index("ix_rubric_ai_requests_tenant_id", "rubric_ai_requests", ["tenant_id"])
    drop_call_guard()
    with op.batch_alter_table("provider_calls") as batch:
        batch.alter_column("run_id", existing_type=sa.Uuid(), nullable=True)
        batch.add_column(sa.Column("rubric_request_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_provider_calls_tenant_id_rubric_request_id_rubric_ai_requests"),
            "rubric_ai_requests",
            ["tenant_id", "rubric_request_id"],
            ["tenant_id", "id"],
        )
        batch.create_unique_constraint(
            op.f("uq_provider_calls_tenant_id_rubric_request_id"),
            ["tenant_id", "rubric_request_id"],
        )
        batch.create_check_constraint(
            op.f("ck_provider_calls_one_owner"),
            "(run_id IS NOT NULL AND rubric_request_id IS NULL) OR "
            "(run_id IS NULL AND rubric_request_id IS NOT NULL)",
        )
    install_guard(
        "rubric_ai_requests",
        "rubric_ai",
        "STARTED",
        (
            "id",
            "tenant_id",
            "created_at",
            "import_id",
            "requested_by",
            "idempotency_key",
            "request_hash",
            "model",
            "spend_cap_usd",
        ),
    )
    install_guard(
        "provider_calls",
        "provider_call",
        "RESERVED",
        (
            "tenant_id",
            "run_id",
            "rubric_request_id",
            "billing_month",
            "model",
            "prompt_version",
            "input_hash",
            "pricing",
            "reserved_usd",
        ),
    )


def install_guard(table, name, initial, columns):
    if op.get_bind().dialect.name == "postgresql":
        condition = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)
        op.execute(f"""CREATE FUNCTION ag_{name}_guard() RETURNS trigger LANGUAGE plpgsql AS $$
          BEGIN IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'AI history is immutable' USING ERRCODE='23514'; END IF;
            IF OLD.status <> '{initial}' OR NEW.status = '{initial}' OR {condition} THEN
              RAISE EXCEPTION 'AI history is immutable' USING ERRCODE='23514'; END IF;
            RETURN NEW; END; $$""")
        op.execute(
            f"CREATE TRIGGER ag_{name}_guard BEFORE UPDATE OR DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION ag_{name}_guard()"
        )
    else:
        condition = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in columns)
        op.execute(
            f"CREATE TRIGGER ag_{name}_update BEFORE UPDATE ON {table} "
            f"WHEN OLD.status <> '{initial}' OR NEW.status = '{initial}' OR {condition} "
            "BEGIN SELECT RAISE(ABORT, 'AI history is immutable'); END"
        )
        op.execute(
            f"CREATE TRIGGER ag_{name}_delete BEFORE DELETE ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'AI history is immutable'); END"
        )


def drop_call_guard():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER ag_provider_call_guard ON provider_calls")
        op.execute("DROP FUNCTION ag_provider_call_guard()")
    else:
        op.execute("DROP TRIGGER IF EXISTS ag_provider_call_update")
        op.execute("DROP TRIGGER IF EXISTS ag_provider_call_delete")


def downgrade():
    drop_call_guard()
    # Explicit downgrade discards this feature's history, as dropping the owner table does.
    op.execute("DELETE FROM provider_calls WHERE rubric_request_id IS NOT NULL")
    with op.batch_alter_table("provider_calls") as batch:
        batch.drop_constraint(op.f("ck_provider_calls_one_owner"), type_="check")
        batch.drop_constraint(op.f("uq_provider_calls_tenant_id_rubric_request_id"), type_="unique")
        batch.drop_constraint(
            op.f("fk_provider_calls_tenant_id_rubric_request_id_rubric_ai_requests"),
            type_="foreignkey",
        )
        batch.drop_column("rubric_request_id")
        batch.alter_column("run_id", existing_type=sa.Uuid(), nullable=False)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION ag_rubric_ai_guard() CASCADE")
    op.drop_table("rubric_ai_requests")
    importlib.import_module(
        "backend.migrations.versions.0004_openai_grading_ledger"
    ).install_call_guard()
