"""foundation

Revision ID: 0001
Revises:
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Explicit initial schema; keep historical migrations independent of current models.
    op.create_table(
        "users",
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_users_tenant_id_id")),
    )
    op.create_index(op.f("ix_users_tenant_id"), "users", ["tenant_id"], unique=False)
    op.create_table(
        "audit_events",
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column(
            "details",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["users.tenant_id", "users.id"],
            name=op.f("fk_audit_events_tenant_id_actor_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_events")),
    )
    op.create_index(op.f("ix_audit_events_tenant_id"), "audit_events", ["tenant_id"], unique=False)
    op.create_table(
        "courses",
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "owner_id"],
            ["users.tenant_id", "users.id"],
            name=op.f("fk_courses_tenant_id_owner_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_courses")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_courses_tenant_id_id")),
    )
    op.create_index(op.f("ix_courses_tenant_id"), "courses", ["tenant_id"], unique=False)
    op.create_table(
        "assignments",
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("assignment_type", sa.String(length=30), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("max_points", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("budget_limit_usd", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('DRAFT','RUBRIC_REVIEW','APPROVED','ARCHIVED')",
            name=op.f("ck_assignments_status"),
        ),
        sa.CheckConstraint("budget_limit_usd > 0", name=op.f("ck_assignments_positive_budget")),
        sa.CheckConstraint("max_points > 0", name=op.f("ck_assignments_positive_max")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "course_id"],
            ["courses.tenant_id", "courses.id"],
            name=op.f("fk_assignments_tenant_id_course_id_courses"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assignments")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_assignments_tenant_id_id")),
    )
    op.create_index(op.f("ix_assignments_tenant_id"), "assignments", ["tenant_id"], unique=False)
    op.create_table(
        "course_memberships",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "role IN ('owner','instructor','grader','viewer')",
            name=op.f("ck_course_memberships_role"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "course_id"],
            ["courses.tenant_id", "courses.id"],
            name=op.f("fk_course_memberships_tenant_id_course_id_courses"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            name=op.f("fk_course_memberships_tenant_id_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_course_memberships")),
        sa.UniqueConstraint(
            "tenant_id",
            "course_id",
            "user_id",
            name=op.f("uq_course_memberships_tenant_id_course_id_user_id"),
        ),
    )
    op.create_index(
        op.f("ix_course_memberships_tenant_id"), "course_memberships", ["tenant_id"], unique=False
    )
    op.create_table(
        "files",
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("storage_key", sa.String(length=400), nullable=False),
        sa.Column("mime", sa.String(length=120), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("size_bytes >= 0", name=op.f("ck_files_size")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "course_id"],
            ["courses.tenant_id", "courses.id"],
            name=op.f("fk_files_tenant_id_course_id_courses"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_files")),
        sa.UniqueConstraint("storage_key", name=op.f("uq_files_storage_key")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_files_tenant_id_id")),
    )
    op.create_index(op.f("ix_files_tenant_id"), "files", ["tenant_id"], unique=False)
    op.create_table(
        "rubric_versions",
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column(
            "content",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(state = 'DRAFT' AND approved_by IS NULL AND approved_at IS NULL) OR "
            "(state = 'APPROVED' AND approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name=op.f("ck_rubric_versions_approval_metadata"),
        ),
        sa.CheckConstraint("state IN ('DRAFT','APPROVED')", name=op.f("ck_rubric_versions_state")),
        sa.CheckConstraint(
            "version_no > 0 AND revision > 0", name=op.f("ck_rubric_versions_positive_version")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "approved_by"],
            ["users.tenant_id", "users.id"],
            name=op.f("fk_rubric_versions_tenant_id_approved_by_users"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "assignment_id"],
            ["assignments.tenant_id", "assignments.id"],
            name=op.f("fk_rubric_versions_tenant_id_assignment_id_assignments"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rubric_versions")),
        sa.UniqueConstraint(
            "tenant_id",
            "assignment_id",
            "version_no",
            name=op.f("uq_rubric_versions_tenant_id_assignment_id_version_no"),
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_rubric_versions_tenant_id_id")),
    )
    op.create_index(
        op.f("ix_rubric_versions_tenant_id"), "rubric_versions", ["tenant_id"], unique=False
    )
    op.create_table(
        "grading_runs",
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("rubric_version_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("spend_cap_usd", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("spend_cap_usd > 0", name=op.f("ck_grading_runs_positive_cap")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "assignment_id"],
            ["assignments.tenant_id", "assignments.id"],
            name=op.f("fk_grading_runs_tenant_id_assignment_id_assignments"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "rubric_version_id"],
            ["rubric_versions.tenant_id", "rubric_versions.id"],
            name=op.f("fk_grading_runs_tenant_id_rubric_version_id_rubric_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_grading_runs")),
        sa.UniqueConstraint(
            "tenant_id",
            "assignment_id",
            "idempotency_key",
            name=op.f("uq_grading_runs_tenant_id_assignment_id_idempotency_key"),
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_grading_runs_tenant_id_id")),
    )
    op.create_index(op.f("ix_grading_runs_tenant_id"), "grading_runs", ["tenant_id"], unique=False)
    op.create_table(
        "questions",
        sa.Column("rubric_version_id", sa.Uuid(), nullable=False),
        sa.Column("external_id", sa.String(length=80), nullable=False),
        sa.Column("question_type", sa.String(length=30), nullable=False),
        sa.Column("max_points", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column(
            "rules",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("max_points > 0", name=op.f("ck_questions_positive_max")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "rubric_version_id"],
            ["rubric_versions.tenant_id", "rubric_versions.id"],
            name=op.f("fk_questions_tenant_id_rubric_version_id_rubric_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_questions")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_questions_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "rubric_version_id",
            "external_id",
            name=op.f("uq_questions_tenant_id_rubric_version_id_external_id"),
        ),
    )
    op.create_index(op.f("ix_questions_tenant_id"), "questions", ["tenant_id"], unique=False)
    op.create_table(
        "submissions",
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("rubric_version_id", sa.Uuid(), nullable=True),
        sa.Column("file_id", sa.Uuid(), nullable=True),
        sa.Column("pseudonym", sa.String(length=80), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('UPLOADED','PROCESSING','READY','GRADING','REVIEW_REQUIRED',"
            "'READY_FOR_APPROVAL','APPROVED','EXPORTED','FAILED','CANCELLED')",
            name=op.f("ck_submissions_status"),
        ),
        sa.CheckConstraint("revision > 0", name=op.f("ck_submissions_positive_revision")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "assignment_id"],
            ["assignments.tenant_id", "assignments.id"],
            name=op.f("fk_submissions_tenant_id_assignment_id_assignments"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            ["files.tenant_id", "files.id"],
            name=op.f("fk_submissions_tenant_id_file_id_files"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "rubric_version_id"],
            ["rubric_versions.tenant_id", "rubric_versions.id"],
            name=op.f("fk_submissions_tenant_id_rubric_version_id_rubric_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_submissions")),
        sa.UniqueConstraint(
            "tenant_id",
            "assignment_id",
            "pseudonym",
            "revision",
            name=op.f("uq_submissions_tenant_id_assignment_id_pseudonym_revision"),
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_submissions_tenant_id_id")),
    )
    op.create_index(op.f("ix_submissions_tenant_id"), "submissions", ["tenant_id"], unique=False)
    op.create_table(
        "criteria",
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("external_id", sa.String(length=80), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("max_points", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("increment", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "max_points > 0 AND increment > 0", name=op.f("ck_criteria_positive_points")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "question_id"],
            ["questions.tenant_id", "questions.id"],
            name=op.f("fk_criteria_tenant_id_question_id_questions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_criteria")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_criteria_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "question_id",
            "external_id",
            name=op.f("uq_criteria_tenant_id_question_id_external_id"),
        ),
    )
    op.create_index(op.f("ix_criteria_tenant_id"), "criteria", ["tenant_id"], unique=False)
    op.create_table(
        "grading_attempts",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("tier", sa.Integer(), nullable=False),
        sa.Column("prompt_version", sa.String(length=80), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "result",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "attempt_no > 0 AND tier >= 0 AND tier <= 3",
            name=op.f("ck_grading_attempts_attempt_tier"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "question_id"],
            ["questions.tenant_id", "questions.id"],
            name=op.f("fk_grading_attempts_tenant_id_question_id_questions"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["grading_runs.tenant_id", "grading_runs.id"],
            name=op.f("fk_grading_attempts_tenant_id_run_id_grading_runs"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "submission_id"],
            ["submissions.tenant_id", "submissions.id"],
            name=op.f("fk_grading_attempts_tenant_id_submission_id_submissions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_grading_attempts")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_grading_attempts_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "run_id",
            "submission_id",
            "question_id",
            "attempt_no",
            name=op.f("uq_grading_attempts_tenant_id_run_id_submission_id_question_id_attempt_no"),
        ),
    )
    op.create_index(
        op.f("ix_grading_attempts_tenant_id"), "grading_attempts", ["tenant_id"], unique=False
    )
    op.create_table(
        "grade_decisions",
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("chosen_attempt_id", sa.Uuid(), nullable=True),
        sa.Column("points", sa.Numeric(precision=8, scale=2), nullable=True),
        sa.Column("state", sa.String(length=30), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "points IS NULL OR points >= 0", name=op.f("ck_grade_decisions_nonnegative_points")
        ),
        sa.CheckConstraint("version > 0", name=op.f("ck_grade_decisions_positive_version")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "chosen_attempt_id"],
            ["grading_attempts.tenant_id", "grading_attempts.id"],
            name=op.f("fk_grade_decisions_tenant_id_chosen_attempt_id_grading_attempts"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "question_id"],
            ["questions.tenant_id", "questions.id"],
            name=op.f("fk_grade_decisions_tenant_id_question_id_questions"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "reviewer_id"],
            ["users.tenant_id", "users.id"],
            name=op.f("fk_grade_decisions_tenant_id_reviewer_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "submission_id"],
            ["submissions.tenant_id", "submissions.id"],
            name=op.f("fk_grade_decisions_tenant_id_submission_id_submissions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_grade_decisions")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_grade_decisions_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "submission_id",
            "question_id",
            "version",
            name=op.f("uq_grade_decisions_tenant_id_submission_id_question_id_version"),
        ),
    )
    op.create_index(
        op.f("ix_grade_decisions_tenant_id"), "grade_decisions", ["tenant_id"], unique=False
    )
    op.create_table(
        "reviews",
        sa.Column("decision_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("resolved_by", sa.Uuid(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision > 0", name=op.f("ck_reviews_positive_revision")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "decision_id"],
            ["grade_decisions.tenant_id", "grade_decisions.id"],
            name=op.f("fk_reviews_tenant_id_decision_id_grade_decisions"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "resolved_by"],
            ["users.tenant_id", "users.id"],
            name=op.f("fk_reviews_tenant_id_resolved_by_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reviews")),
    )
    op.create_index(op.f("ix_reviews_tenant_id"), "reviews", ["tenant_id"], unique=False)


def downgrade() -> None:
    # Explicit initial schema; keep historical migrations independent of current models.
    op.drop_index(op.f("ix_reviews_tenant_id"), table_name="reviews")
    op.drop_table("reviews")
    op.drop_index(op.f("ix_grade_decisions_tenant_id"), table_name="grade_decisions")
    op.drop_table("grade_decisions")
    op.drop_index(op.f("ix_grading_attempts_tenant_id"), table_name="grading_attempts")
    op.drop_table("grading_attempts")
    op.drop_index(op.f("ix_criteria_tenant_id"), table_name="criteria")
    op.drop_table("criteria")
    op.drop_index(op.f("ix_submissions_tenant_id"), table_name="submissions")
    op.drop_table("submissions")
    op.drop_index(op.f("ix_questions_tenant_id"), table_name="questions")
    op.drop_table("questions")
    op.drop_index(op.f("ix_grading_runs_tenant_id"), table_name="grading_runs")
    op.drop_table("grading_runs")
    op.drop_index(op.f("ix_rubric_versions_tenant_id"), table_name="rubric_versions")
    op.drop_table("rubric_versions")
    op.drop_index(op.f("ix_files_tenant_id"), table_name="files")
    op.drop_table("files")
    op.drop_index(op.f("ix_course_memberships_tenant_id"), table_name="course_memberships")
    op.drop_table("course_memberships")
    op.drop_index(op.f("ix_assignments_tenant_id"), table_name="assignments")
    op.drop_table("assignments")
    op.drop_index(op.f("ix_courses_tenant_id"), table_name="courses")
    op.drop_table("courses")
    op.drop_index(op.f("ix_audit_events_tenant_id"), table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_index(op.f("ix_users_tenant_id"), table_name="users")
    op.drop_table("users")
