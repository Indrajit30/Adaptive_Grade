"""Region-based handwriting transcription and immutable human confirmation.

Revision ID: 0007
Revises: 0006
"""

import importlib

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def previous():
    return importlib.import_module("backend.migrations.versions.0006_rubric_ai_requests")


def upgrade():
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

    def shared():
        return [
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("tenant_id", sa.Uuid(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("document_id", sa.Uuid(), nullable=False),
            sa.Column("question_id", sa.String(80), nullable=False),
            sa.Column("page", sa.Integer(), nullable=False),
            sa.Column("bbox", json_type, nullable=False),
            sa.Column("idempotency_key", sa.String(120), nullable=False),
            sa.Column("request_hash", sa.String(64), nullable=False),
            sa.UniqueConstraint("tenant_id", "id"),
            sa.UniqueConstraint("tenant_id", "document_id", "idempotency_key"),
            sa.ForeignKeyConstraint(
                ["tenant_id", "document_id"], ["document_uploads.tenant_id", "document_uploads.id"]
            ),
        ]

    op.create_table(
        "transcription_requests",
        *shared(),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("crop_file_id", sa.Uuid(), nullable=False),
        sa.Column("crop_metadata", json_type, nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("spend_cap_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("proposal", json_type),
        sa.Column("error_code", sa.String(80)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["tenant_id", "requested_by"], ["users.tenant_id", "users.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "crop_file_id"], ["files.tenant_id", "files.id"]),
        sa.CheckConstraint("status IN ('STARTED','COMPLETED','FAILED')", name="status"),
        sa.CheckConstraint("spend_cap_usd > 0", name="positive_cap"),
    )
    op.create_table(
        "confirmed_transcriptions",
        *shared(),
        sa.Column("confirmed_by", sa.Uuid(), nullable=False),
        sa.Column("ai_request_id", sa.Uuid()),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "confirmed_by"], ["users.tenant_id", "users.id"]),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ai_request_id"],
            ["transcription_requests.tenant_id", "transcription_requests.id"],
        ),
        sa.CheckConstraint(
            "status IN ('answered','blank','ambiguous','illegible','crossed_out')", name="status"
        ),
    )
    for table in ("transcription_requests", "confirmed_transcriptions"):
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])
    previous().drop_call_guard()
    with op.batch_alter_table("provider_calls") as batch:
        batch.drop_constraint(op.f("ck_provider_calls_one_owner"), type_="check")
        batch.add_column(sa.Column("transcription_request_id", sa.Uuid()))
        batch.create_foreign_key(
            op.f("fk_provider_calls_tenant_id_transcription_request_id_transcription_requests"),
            "transcription_requests",
            ["tenant_id", "transcription_request_id"],
            ["tenant_id", "id"],
        )
        batch.create_unique_constraint(
            op.f("uq_provider_calls_tenant_id_transcription_request_id"),
            ["tenant_id", "transcription_request_id"],
        )
        batch.create_check_constraint(
            op.f("ck_provider_calls_one_owner"),
            "(run_id IS NOT NULL AND rubric_request_id IS NULL "
            "AND transcription_request_id IS NULL) OR "
            "(run_id IS NULL AND rubric_request_id IS NOT NULL "
            "AND transcription_request_id IS NULL) OR "
            "(run_id IS NULL AND rubric_request_id IS NULL "
            "AND transcription_request_id IS NOT NULL)",
        )
    previous().install_guard(
        "provider_calls",
        "provider_call",
        "RESERVED",
        (
            "tenant_id",
            "run_id",
            "rubric_request_id",
            "transcription_request_id",
            "billing_month",
            "model",
            "prompt_version",
            "input_hash",
            "pricing",
            "reserved_usd",
        ),
    )
    previous().install_guard(
        "transcription_requests",
        "transcription_request",
        "STARTED",
        (
            "id",
            "created_at",
            "tenant_id",
            "document_id",
            "requested_by",
            "crop_file_id",
            "question_id",
            "page",
            "bbox",
            "crop_metadata",
            "idempotency_key",
            "request_hash",
            "model",
            "spend_cap_usd",
        ),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION ag_transcription_guard() RETURNS trigger
          LANGUAGE plpgsql AS $$ BEGIN
          RAISE EXCEPTION 'Confirmed transcription is immutable' USING ERRCODE='23514';
          END; $$""")
        op.execute(
            "CREATE TRIGGER ag_transcription_guard BEFORE UPDATE OR DELETE "
            "ON confirmed_transcriptions "
            "FOR EACH ROW EXECUTE FUNCTION ag_transcription_guard()"
        )
    else:
        for action in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER ag_transcription_{action.lower()} BEFORE {action} "
                "ON confirmed_transcriptions BEGIN "
                "SELECT RAISE(ABORT, 'Confirmed transcription is immutable'); END"
            )


def downgrade():
    previous().drop_call_guard()
    op.execute("DELETE FROM provider_calls WHERE transcription_request_id IS NOT NULL")
    with op.batch_alter_table("provider_calls") as batch:
        batch.drop_constraint(op.f("ck_provider_calls_one_owner"), type_="check")
        batch.drop_constraint(
            op.f("uq_provider_calls_tenant_id_transcription_request_id"), type_="unique"
        )
        batch.drop_constraint(
            op.f("fk_provider_calls_tenant_id_transcription_request_id_transcription_requests"),
            type_="foreignkey",
        )
        batch.drop_column("transcription_request_id")
        batch.create_check_constraint(
            op.f("ck_provider_calls_one_owner"),
            "(run_id IS NOT NULL AND rubric_request_id IS NULL) OR "
            "(run_id IS NULL AND rubric_request_id IS NOT NULL)",
        )
    op.drop_table("confirmed_transcriptions")
    op.drop_table("transcription_requests")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION ag_transcription_guard()")
        op.execute("DROP FUNCTION ag_transcription_request_guard()")
    previous().install_guard(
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
