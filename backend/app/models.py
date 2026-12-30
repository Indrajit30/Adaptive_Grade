"""Relational models; service operations own workflow transitions."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    Numeric,
    String,
    UniqueConstraint,
    event,
    inspect,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

JSON_VALUE = JSON().with_variant(JSONB(), "postgresql")
POINTS = Numeric(8, 2)


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Owned:
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


def tenant_fk(column: str, table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["tenant_id", column], [f"{table}.tenant_id", f"{table}.id"])


class User(Owned, Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("tenant_id", "id"),)
    display_name: Mapped[str] = mapped_column(String(120))


class Course(Owned, Base):
    __tablename__ = "courses"
    __table_args__ = (UniqueConstraint("tenant_id", "id"), tenant_fk("owner_id", "users"))
    title: Mapped[str] = mapped_column(String(200))
    owner_id: Mapped[UUID]
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": revision}


class Membership(Owned, Base):
    __tablename__ = "course_memberships"
    __table_args__ = (
        tenant_fk("user_id", "users"),
        tenant_fk("course_id", "courses"),
        UniqueConstraint("tenant_id", "course_id", "user_id"),
        CheckConstraint("role IN ('owner','instructor','grader','viewer')", name="role"),
    )
    user_id: Mapped[UUID]
    course_id: Mapped[UUID]
    role: Mapped[str] = mapped_column(String(20))


class Assignment(Owned, Base):
    __tablename__ = "assignments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        tenant_fk("course_id", "courses"),
        CheckConstraint("max_points > 0", name="positive_max"),
        CheckConstraint("budget_limit_usd > 0", name="positive_budget"),
        CheckConstraint("status IN ('DRAFT','RUBRIC_REVIEW','APPROVED','ARCHIVED')", name="status"),
        CheckConstraint("kind IN ('assignment','exam')", name="kind"),
    )
    course_id: Mapped[UUID]
    title: Mapped[str] = mapped_column(String(200))
    assignment_type: Mapped[str] = mapped_column(String(30), default="typed")
    kind: Mapped[str] = mapped_column(String(20), default="assignment", server_default="assignment")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": revision}
    status: Mapped[str] = mapped_column(String(30), default="DRAFT")
    max_points: Mapped[Decimal] = mapped_column(POINTS)
    budget_limit_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal("5"))


class RubricVersion(Owned, Base):
    __tablename__ = "rubric_versions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "assignment_id", "version_no"),
        tenant_fk("assignment_id", "assignments"),
        tenant_fk("approved_by", "users"),
        CheckConstraint("version_no > 0 AND revision > 0", name="positive_version"),
        CheckConstraint("state IN ('DRAFT','APPROVED')", name="state"),
        CheckConstraint(
            "(state = 'DRAFT' AND approved_by IS NULL AND approved_at IS NULL) OR "
            "(state = 'APPROVED' AND approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name="approval_metadata",
        ),
    )
    assignment_id: Mapped[UUID]
    version_no: Mapped[int] = mapped_column(Integer, default=1)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(20), default="DRAFT")
    content: Mapped[dict] = mapped_column(JSON_VALUE)
    content_hash: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[UUID | None]
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __mapper_args__ = {"version_id_col": revision}


class Question(Owned, Base):
    __tablename__ = "questions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "rubric_version_id", "external_id"),
        tenant_fk("rubric_version_id", "rubric_versions"),
        CheckConstraint("max_points > 0", name="positive_max"),
    )
    rubric_version_id: Mapped[UUID]
    external_id: Mapped[str] = mapped_column(String(80))
    question_type: Mapped[str] = mapped_column(String(30))
    max_points: Mapped[Decimal] = mapped_column(POINTS)
    rules: Mapped[dict] = mapped_column(JSON_VALUE)


class Criterion(Owned, Base):
    __tablename__ = "criteria"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "question_id", "external_id"),
        tenant_fk("question_id", "questions"),
        CheckConstraint("max_points > 0 AND increment > 0", name="positive_points"),
    )
    question_id: Mapped[UUID]
    external_id: Mapped[str] = mapped_column(String(80))
    description: Mapped[str]
    max_points: Mapped[Decimal] = mapped_column(POINTS)
    increment: Mapped[Decimal] = mapped_column(POINTS)


class File(Owned, Base):
    __tablename__ = "files"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("storage_key"),
        tenant_fk("course_id", "courses"),
        CheckConstraint("size_bytes >= 0", name="size"),
    )
    course_id: Mapped[UUID]
    storage_key: Mapped[str] = mapped_column(String(400))
    mime: Mapped[str] = mapped_column(String(120))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    status: Mapped[str] = mapped_column(String(30), default="STORED")


class Submission(Owned, Base):
    __tablename__ = "submissions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "assignment_id", "pseudonym", "revision"),
        UniqueConstraint("tenant_id", "assignment_id", "idempotency_key"),
        tenant_fk("assignment_id", "assignments"),
        tenant_fk("rubric_version_id", "rubric_versions"),
        tenant_fk("file_id", "files"),
        tenant_fk("approved_by", "users"),
        CheckConstraint("revision > 0", name="positive_revision"),
        CheckConstraint(
            "status IN ('UPLOADED','PROCESSING','READY','GRADING','REVIEW_REQUIRED',"
            "'READY_FOR_APPROVAL','APPROVED','EXPORTED','FAILED','CANCELLED')",
            name="status",
        ),
    )
    assignment_id: Mapped[UUID]
    rubric_version_id: Mapped[UUID | None]
    file_id: Mapped[UUID | None]
    pseudonym: Mapped[str] = mapped_column(String(80))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(30), default="UPLOADED")
    idempotency_key: Mapped[str | None] = mapped_column(String(120))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    lock_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    approved_by: Mapped[UUID | None]
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __mapper_args__ = {"version_id_col": lock_version}


class Run(Owned, Base):
    __tablename__ = "grading_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "assignment_id", "idempotency_key"),
        tenant_fk("assignment_id", "assignments"),
        tenant_fk("rubric_version_id", "rubric_versions"),
        CheckConstraint("spend_cap_usd > 0", name="positive_cap"),
    )
    assignment_id: Mapped[UUID]
    rubric_version_id: Mapped[UUID]
    idempotency_key: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(30), default="PENDING")
    spend_cap_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(80))
    provider: Mapped[str] = mapped_column(String(20), default="fake", server_default="fake")
    grading_strategy: Mapped[str] = mapped_column(
        String(40), default="text_only", server_default="text_only"
    )
    options: Mapped[dict] = mapped_column(JSON_VALUE, default=dict, server_default="{}")
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_mode: Mapped[str] = mapped_column(
        String(20), default="synchronous", server_default="synchronous"
    )
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": revision}


class Attempt(Owned, Base):
    __tablename__ = "grading_attempts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "run_id", "submission_id", "question_id", "attempt_no"),
        tenant_fk("run_id", "grading_runs"),
        tenant_fk("submission_id", "submissions"),
        tenant_fk("question_id", "questions"),
        tenant_fk("provider_call_id", "provider_calls"),
        CheckConstraint("attempt_no > 0 AND tier >= 0 AND tier <= 3", name="attempt_tier"),
    )
    run_id: Mapped[UUID]
    submission_id: Mapped[UUID]
    question_id: Mapped[UUID]
    attempt_no: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(80))
    model: Mapped[str] = mapped_column(String(120))
    tier: Mapped[int] = mapped_column(Integer)
    prompt_version: Mapped[str] = mapped_column(String(80))
    input_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON_VALUE)
    provider_call_id: Mapped[UUID | None]


class Decision(Owned, Base):
    __tablename__ = "grade_decisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "submission_id", "question_id", "version"),
        tenant_fk("submission_id", "submissions"),
        tenant_fk("question_id", "questions"),
        tenant_fk("chosen_attempt_id", "grading_attempts"),
        tenant_fk("reviewer_id", "users"),
        CheckConstraint("points IS NULL OR points >= 0", name="nonnegative_points"),
        CheckConstraint("version > 0", name="positive_version"),
    )
    submission_id: Mapped[UUID]
    question_id: Mapped[UUID]
    chosen_attempt_id: Mapped[UUID | None]
    points: Mapped[Decimal | None] = mapped_column(POINTS)
    state: Mapped[str] = mapped_column(String(30), default="PROPOSED")
    reviewer_id: Mapped[UUID | None]
    reason: Mapped[str]
    version: Mapped[int] = mapped_column(Integer, default=1)
    criterion_scores: Mapped[list] = mapped_column(JSON_VALUE, default=list, server_default="[]")


class Review(Owned, Base):
    __tablename__ = "reviews"
    __table_args__ = (
        tenant_fk("decision_id", "grade_decisions"),
        tenant_fk("resolved_by", "users"),
        CheckConstraint("revision > 0", name="positive_revision"),
    )
    decision_id: Mapped[UUID]
    reason: Mapped[str]
    status: Mapped[str] = mapped_column(String(30), default="OPEN")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    resolved_by: Mapped[UUID | None]
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __mapper_args__ = {"version_id_col": revision}


class AuditEvent(Owned, Base):
    __tablename__ = "audit_events"
    __table_args__ = (tenant_fk("actor_id", "users"),)
    actor_id: Mapped[UUID]
    action: Mapped[str] = mapped_column(String(80))
    subject_id: Mapped[UUID]
    reason: Mapped[str]
    details: Mapped[dict] = mapped_column(JSON_VALUE, default=dict)


class AnswerSegment(Owned, Base):
    __tablename__ = "answer_segments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "submission_id", "question_id"),
        tenant_fk("submission_id", "submissions"),
        tenant_fk("question_id", "questions"),
        tenant_fk("file_id", "files"),
    )
    submission_id: Mapped[UUID]
    question_id: Mapped[UUID]
    file_id: Mapped[UUID]
    text: Mapped[str]
    answer_status: Mapped[str] = mapped_column(String(30))
    source: Mapped[dict] = mapped_column(JSON_VALUE, default=dict, server_default="{}")


class GradingJob(Owned, Base):
    __tablename__ = "grading_jobs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "run_id", "submission_id"),
        UniqueConstraint("tenant_id", "submission_id"),
        tenant_fk("run_id", "grading_runs"),
        tenant_fk("submission_id", "submissions"),
        tenant_fk("requested_by", "users"),
        CheckConstraint(
            "status IN ('QUEUED','PROCESSING','SUCCEEDED','FAILED','CANCELLED')", name="status"
        ),
        CheckConstraint(
            "revision > 0 AND attempt_count >= 0 AND recovery_count >= 0", name="counts"
        ),
        CheckConstraint(
            "(status = 'PROCESSING' AND lease_token IS NOT NULL AND lease_until IS NOT NULL) OR "
            "(status <> 'PROCESSING' AND lease_token IS NULL AND lease_until IS NULL)",
            name="lease",
        ),
    )
    run_id: Mapped[UUID]
    submission_id: Mapped[UUID]
    source_fingerprint: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[UUID]
    revision: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(30), default="QUEUED", index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    recovery_count: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(300))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    __mapper_args__ = {"version_id_col": revision}


class GradingJobAttempt(Owned, Base):
    __tablename__ = "grading_job_attempts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "job_id", "number"),
        tenant_fk("job_id", "grading_jobs"),
        tenant_fk("requested_by", "users"),
        CheckConstraint("number > 0", name="positive_number"),
        CheckConstraint(
            "(status = 'PROCESSING' AND finished_at IS NULL) OR "
            "(status <> 'PROCESSING' AND finished_at IS NOT NULL)",
            name="finish",
        ),
        CheckConstraint(
            "status IN ('PROCESSING','SUCCEEDED','FAILED','CANCELLED','INTERRUPTED')", name="status"
        ),
    )
    job_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    number: Mapped[int]
    lease_token: Mapped[UUID]
    status: Mapped[str] = mapped_column(String(30), default="PROCESSING")
    error_code: Mapped[str | None] = mapped_column(String(60))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GradingAction(Owned, Base):
    __tablename__ = "grading_actions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "run_id", "idempotency_key"),
        tenant_fk("run_id", "grading_runs"),
        tenant_fk("job_id", "grading_jobs"),
        tenant_fk("requested_by", "users"),
        CheckConstraint("action IN ('retry','cancel')", name="action"),
    )
    run_id: Mapped[UUID]
    job_id: Mapped[UUID | None]
    requested_by: Mapped[UUID]
    action: Mapped[str] = mapped_column(String(20))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))


class IntakeBatch(Owned, Base):
    __tablename__ = "intake_batches"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "assignment_id", "idempotency_key"),
        tenant_fk("assignment_id", "assignments"),
        tenant_fk("rubric_version_id", "rubric_versions"),
        tenant_fk("requested_by", "users"),
    )
    assignment_id: Mapped[UUID]
    rubric_version_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))


class IntakeJob(Owned, Base):
    __tablename__ = "intake_jobs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "batch_id", "client_key"),
        tenant_fk("batch_id", "intake_batches"),
        tenant_fk("requested_by", "users"),
        tenant_fk("file_id", "files"),
        tenant_fk("document_id", "document_uploads"),
        CheckConstraint(
            "status IN ('AWAITING_UPLOAD','QUEUED','PROCESSING','SUCCEEDED','FAILED','CANCELLED')",
            name="status",
        ),
        CheckConstraint(
            "expected_size > 0 AND revision > 0 AND attempt_count >= 0 AND recovery_count >= 0",
            name="counts",
        ),
        CheckConstraint(
            "(file_id IS NULL AND content_sha256 IS NULL) OR "
            "(file_id IS NOT NULL AND content_sha256 IS NOT NULL)",
            name="file_metadata",
        ),
        CheckConstraint(
            "status NOT IN ('QUEUED','PROCESSING','SUCCEEDED') OR file_id IS NOT NULL",
            name="queued_source",
        ),
        CheckConstraint("status <> 'AWAITING_UPLOAD' OR file_id IS NULL", name="awaiting_source"),
        CheckConstraint(
            "(status = 'SUCCEEDED' AND document_id IS NOT NULL) OR "
            "(status <> 'SUCCEEDED' AND document_id IS NULL)",
            name="result",
        ),
        CheckConstraint(
            "(status = 'PROCESSING' AND lease_token IS NOT NULL AND lease_until IS NOT NULL) OR "
            "(status <> 'PROCESSING' AND lease_token IS NULL AND lease_until IS NULL)",
            name="lease",
        ),
    )
    batch_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    client_key: Mapped[UUID]
    display_name: Mapped[str] = mapped_column(String(200))
    pseudonym: Mapped[str] = mapped_column(String(80), default="")
    expected_size: Mapped[int]
    revision: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(30), default="AWAITING_UPLOAD", index=True)
    file_id: Mapped[UUID | None]
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    document_id: Mapped[UUID | None]
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    recovery_count: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(300))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    __mapper_args__ = {"version_id_col": revision}


class IntakeAttempt(Owned, Base):
    __tablename__ = "intake_attempts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "job_id", "number"),
        tenant_fk("job_id", "intake_jobs"),
        tenant_fk("requested_by", "users"),
        CheckConstraint("number > 0", name="positive_number"),
        CheckConstraint(
            "status IN ('PROCESSING','SUCCEEDED','FAILED','CANCELLED','INTERRUPTED')", name="status"
        ),
    )
    job_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    number: Mapped[int]
    lease_token: Mapped[UUID]
    status: Mapped[str] = mapped_column(String(30), default="PROCESSING")
    error_code: Mapped[str | None] = mapped_column(String(60))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IntakeAction(Owned, Base):
    __tablename__ = "intake_actions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "job_id", "idempotency_key"),
        tenant_fk("job_id", "intake_jobs"),
        tenant_fk("requested_by", "users"),
    )
    job_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    action: Mapped[str] = mapped_column(String(20))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))


class RubricImport(Owned, Base):
    __tablename__ = "rubric_imports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "assignment_id", "idempotency_key"),
        tenant_fk("assignment_id", "assignments"),
        tenant_fk("file_id", "files"),
    )
    assignment_id: Mapped[UUID]
    file_id: Mapped[UUID]
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    extraction: Mapped[dict] = mapped_column(JSON_VALUE)
    proposal: Mapped[dict] = mapped_column(JSON_VALUE)


class DocumentUpload(Owned, Base):
    __tablename__ = "document_uploads"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "assignment_id", "idempotency_key"),
        tenant_fk("assignment_id", "assignments"),
        tenant_fk("rubric_version_id", "rubric_versions"),
        tenant_fk("file_id", "files"),
        tenant_fk("submission_id", "submissions"),
        tenant_fk("confirmed_by", "users"),
        CheckConstraint("state IN ('MAPPING_REQUIRED','CONFIRMED')", name="state"),
        CheckConstraint("revision > 0", name="positive_revision"),
    )
    assignment_id: Mapped[UUID]
    rubric_version_id: Mapped[UUID]
    file_id: Mapped[UUID]
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    extraction: Mapped[dict] = mapped_column(JSON_VALUE)
    state: Mapped[str] = mapped_column(String(30), default="MAPPING_REQUIRED")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    submission_id: Mapped[UUID | None]
    confirmation_hash: Mapped[str | None] = mapped_column(String(64))
    confirmation: Mapped[dict | None] = mapped_column(JSON_VALUE)
    confirmed_by: Mapped[UUID | None]
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __mapper_args__ = {"version_id_col": revision}


class PaperArchive(Owned, Base):
    __tablename__ = "paper_archives"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "submission_id"),
        UniqueConstraint("tenant_id", "document_id"),
        tenant_fk("assignment_id", "assignments"),
        tenant_fk("submission_id", "submissions"),
        tenant_fk("document_id", "document_uploads"),
        tenant_fk("archived_by", "users"),
    )
    assignment_id: Mapped[UUID]
    submission_id: Mapped[UUID]
    document_id: Mapped[UUID]
    archived_by: Mapped[UUID]
    manifest_sha256: Mapped[str] = mapped_column(String(64))


class CriterionScore(Owned, Base):
    __tablename__ = "criterion_scores"
    __table_args__ = (
        tenant_fk("attempt_id", "grading_attempts"),
        tenant_fk("criterion_id", "criteria"),
        UniqueConstraint("tenant_id", "attempt_id", "criterion_id"),
        CheckConstraint("points IS NULL OR points >= 0", name="nonnegative_points"),
    )
    attempt_id: Mapped[UUID]
    criterion_id: Mapped[UUID]
    points: Mapped[Decimal | None] = mapped_column(POINTS)
    evidence: Mapped[list] = mapped_column(JSON_VALUE)
    reason: Mapped[str]


class RunSubmission(Owned, Base):
    __tablename__ = "run_submissions"
    __table_args__ = (
        tenant_fk("run_id", "grading_runs"),
        tenant_fk("submission_id", "submissions"),
        UniqueConstraint("tenant_id", "run_id", "submission_id"),
    )
    run_id: Mapped[UUID]
    submission_id: Mapped[UUID]


class Export(Owned, Base):
    __tablename__ = "exports"
    __table_args__ = (
        tenant_fk("run_id", "grading_runs"),
        tenant_fk("approved_by", "users"),
        UniqueConstraint("tenant_id", "run_id", "idempotency_key"),
    )
    run_id: Mapped[UUID]
    approved_by: Mapped[UUID]
    idempotency_key: Mapped[str] = mapped_column(String(120))
    snapshot: Mapped[list] = mapped_column(JSON_VALUE)
    content_hash: Mapped[str] = mapped_column(String(64))


class BudgetAccount(Owned, Base):
    __tablename__ = "budget_accounts"
    __table_args__ = (UniqueConstraint("tenant_id"),)


class RubricAIRequest(Owned, Base):
    __tablename__ = "rubric_ai_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "import_id", "idempotency_key"),
        tenant_fk("import_id", "rubric_imports"),
        tenant_fk("requested_by", "users"),
        CheckConstraint("status IN ('STARTED','COMPLETED','FAILED')", name="status"),
        CheckConstraint("spend_cap_usd > 0", name="positive_cap"),
    )
    import_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(120))
    spend_cap_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    status: Mapped[str] = mapped_column(String(20), default="STARTED")
    proposal: Mapped[dict | None] = mapped_column(JSON_VALUE)
    error_code: Mapped[str | None] = mapped_column(String(80))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TranscriptionRequest(Owned, Base):
    __tablename__ = "transcription_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "document_id", "idempotency_key"),
        tenant_fk("document_id", "document_uploads"),
        tenant_fk("requested_by", "users"),
        tenant_fk("crop_file_id", "files"),
        CheckConstraint("status IN ('STARTED','COMPLETED','FAILED')", name="status"),
        CheckConstraint("spend_cap_usd > 0", name="positive_cap"),
    )
    document_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    crop_file_id: Mapped[UUID]
    question_id: Mapped[str] = mapped_column(String(80))
    page: Mapped[int]
    bbox: Mapped[list] = mapped_column(JSON_VALUE)
    crop_metadata: Mapped[dict] = mapped_column(JSON_VALUE)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(120))
    spend_cap_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    status: Mapped[str] = mapped_column(String(20), default="STARTED")
    proposal: Mapped[dict | None] = mapped_column(JSON_VALUE)
    error_code: Mapped[str | None] = mapped_column(String(80))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RecognitionJob(Owned, Base):
    __tablename__ = "recognition_jobs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "document_id"),
        tenant_fk("document_id", "document_uploads"),
        tenant_fk("requested_by", "users"),
        CheckConstraint("spend_cap_usd > 0 AND revision > 0", name="limits"),
        CheckConstraint(
            "status IN ('QUEUED','PROCESSING','REVIEW_REQUIRED','FAILED','CANCELLED')",
            name="status",
        ),
        CheckConstraint(
            "(status = 'PROCESSING' AND lease_token IS NOT NULL AND lease_until IS NOT NULL) OR "
            "(status <> 'PROCESSING' AND lease_token IS NULL AND lease_until IS NULL)",
            name="lease",
        ),
    )
    document_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    source_hash: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    spend_cap_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    policy: Mapped[dict] = mapped_column(JSON_VALUE)
    progress: Mapped[dict] = mapped_column(JSON_VALUE)
    status: Mapped[str] = mapped_column(String(30), default="QUEUED", index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    __mapper_args__ = {"version_id_col": revision}


class PaperLabel(Owned, Base):
    __tablename__ = "paper_labels"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "job_id"),
        tenant_fk("job_id", "automatic_exams"),
        CheckConstraint("revision > 0", name="positive_revision"),
    )
    job_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(80))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    __mapper_args__ = {"version_id_col": revision}


class AutomaticExam(Owned, Base):
    __tablename__ = "automatic_exams"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "document_id"),
        tenant_fk("document_id", "document_uploads"),
        tenant_fk("requested_by", "users"),
        tenant_fk("reading_job_id", "recognition_jobs"),
        tenant_fk("submission_id", "submissions"),
        tenant_fk("run_id", "grading_runs"),
        CheckConstraint("spend_cap_usd > 0 AND revision > 0", name="limits"),
        CheckConstraint(
            "status IN ('QUEUED','READING','GRADING','REVIEW_REQUIRED',"
            "'READY_FOR_APPROVAL','FAILED')",
            name="status",
        ),
    )
    options: Mapped[dict] = mapped_column(JSON_VALUE, default=dict, server_default="{}")
    document_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    grading_strategy: Mapped[str] = mapped_column(
        String(40), default="text_only", server_default="text_only"
    )
    pseudonym: Mapped[str] = mapped_column(String(80))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    spend_cap_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    status: Mapped[str] = mapped_column(String(30), default="QUEUED", index=True)
    reading_job_id: Mapped[UUID | None]
    submission_id: Mapped[UUID | None]
    run_id: Mapped[UUID | None]
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    __mapper_args__ = {"version_id_col": revision}


class SourceImage(Owned, Base):
    __tablename__ = "source_images"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "document_id", "cache_key"),
        tenant_fk("document_id", "document_uploads"),
        tenant_fk("file_id", "files"),
    )
    document_id: Mapped[UUID]
    file_id: Mapped[UUID]
    cache_key: Mapped[str] = mapped_column(String(64))
    page: Mapped[int]
    bbox: Mapped[list] = mapped_column(JSON_VALUE)
    metadata_json: Mapped[dict] = mapped_column(JSON_VALUE)


class SourceCorrection(Owned, Base):
    __tablename__ = "source_corrections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "submission_id", "idempotency_key"),
        tenant_fk("submission_id", "submissions"),
        tenant_fk("reviewer_id", "users"),
        tenant_fk("document_id", "document_uploads"),
    )
    submission_id: Mapped[UUID]
    document_id: Mapped[UUID]
    reviewer_id: Mapped[UUID]
    question_id: Mapped[str] = mapped_column(String(80))
    criterion_ids: Mapped[list] = mapped_column(JSON_VALUE)
    correction: Mapped[dict] = mapped_column(JSON_VALUE)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str]


class ConfirmedTranscription(Owned, Base):
    __tablename__ = "confirmed_transcriptions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "document_id", "idempotency_key"),
        tenant_fk("document_id", "document_uploads"),
        tenant_fk("confirmed_by", "users"),
        tenant_fk("ai_request_id", "transcription_requests"),
        CheckConstraint(
            "status IN ('answered','blank','ambiguous','illegible','crossed_out')", name="status"
        ),
    )
    document_id: Mapped[UUID]
    confirmed_by: Mapped[UUID]
    ai_request_id: Mapped[UUID | None]
    question_id: Mapped[str] = mapped_column(String(80))
    page: Mapped[int]
    bbox: Mapped[list] = mapped_column(JSON_VALUE)
    text: Mapped[str]
    status: Mapped[str] = mapped_column(String(30))
    reason: Mapped[str]
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))


class ProviderCall(Owned, Base):
    __tablename__ = "provider_calls"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        tenant_fk("run_id", "grading_runs"),
        tenant_fk("rubric_request_id", "rubric_ai_requests"),
        tenant_fk("transcription_request_id", "transcription_requests"),
        UniqueConstraint("tenant_id", "transcription_request_id"),
        UniqueConstraint("tenant_id", "rubric_request_id"),
        CheckConstraint(
            "(run_id IS NOT NULL AND rubric_request_id IS NULL "
            "AND transcription_request_id IS NULL) OR "
            "(run_id IS NULL AND rubric_request_id IS NOT NULL "
            "AND transcription_request_id IS NULL) OR "
            "(run_id IS NULL AND rubric_request_id IS NULL "
            "AND transcription_request_id IS NOT NULL)",
            name="one_owner",
        ),
        CheckConstraint(
            "reserved_usd >= 0 AND (usage_cost_usd IS NULL OR usage_cost_usd >= 0)",
            name="nonnegative_cost",
        ),
        CheckConstraint("status IN ('RESERVED','SUCCEEDED','FAILED','UNCERTAIN')", name="status"),
    )
    run_id: Mapped[UUID | None]
    rubric_request_id: Mapped[UUID | None]
    transcription_request_id: Mapped[UUID | None]
    billing_month: Mapped[str] = mapped_column(String(7))
    status: Mapped[str] = mapped_column(String(20), default="RESERVED")
    model: Mapped[str] = mapped_column(String(120))
    prompt_version: Mapped[str] = mapped_column(String(80))
    input_hash: Mapped[str] = mapped_column(String(64))
    pricing: Mapped[dict] = mapped_column(JSON_VALUE)
    reserved_usd: Mapped[Decimal] = mapped_column(Numeric(18, 9))
    usage_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 9))
    usage: Mapped[dict | None] = mapped_column(JSON_VALUE)
    request_id: Mapped[str | None] = mapped_column(String(200))
    response_id: Mapped[str | None] = mapped_column(String(200))
    response_model: Mapped[str | None] = mapped_column(String(120))
    error_code: Mapped[str | None] = mapped_column(String(80))
    result: Mapped[dict | None] = mapped_column(JSON_VALUE)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@event.listens_for(Session, "before_flush")
def preserve_history(session, _context, _instances):
    """ORM guard complements migration-installed DB triggers for immutable records."""
    immutable = (
        Attempt,
        PaperArchive,
        CriterionScore,
        Decision,
        AuditEvent,
        Export,
        AnswerSegment,
        RubricImport,
        ConfirmedTranscription,
        SourceCorrection,
        SourceImage,
    )
    for obj in session.new:
        if isinstance(obj, (Question, Criterion)):
            question = obj if isinstance(obj, Question) else session.get(Question, obj.question_id)
            if question is not None:
                rubric = session.get(RubricVersion, question.rubric_version_id)
                if rubric is not None and rubric.state == "APPROVED":
                    raise ValueError("Approved rubric criteria are immutable")
    for obj in session.dirty.union(session.deleted):
        if not session.is_modified(obj) and obj not in session.deleted:
            continue
        if isinstance(obj, RecognitionJob):
            state = inspect(obj)
            previous = (state.attrs.status.history.deleted or [obj.status])[0]
            if (
                obj in session.deleted
                or previous in {"REVIEW_REQUIRED", "FAILED", "CANCELLED"}
                or any(
                    state.attrs[f].history.has_changes()
                    for f in (
                        "id",
                        "tenant_id",
                        "created_at",
                        "document_id",
                        "requested_by",
                        "source_hash",
                        "idempotency_key",
                        "request_hash",
                        "spend_cap_usd",
                        "policy",
                    )
                )
            ):
                raise ValueError("Recognition authorization and completed history are immutable")
        if isinstance(obj, GradingAction):
            raise ValueError("Grading actions are immutable")
        if isinstance(obj, (GradingJob, GradingJobAttempt)):
            state = inspect(obj)
            old = state.attrs.status.history.deleted
            previous = old[0] if old else obj.status
            protected = (
                ["id", "tenant_id", "created_at", "job_id", "requested_by", "number", "lease_token"]
                if isinstance(obj, GradingJobAttempt)
                else [
                    "id",
                    "tenant_id",
                    "created_at",
                    "run_id",
                    "submission_id",
                    "source_fingerprint",
                ]
            )
            terminal = (
                previous != "PROCESSING"
                if isinstance(obj, GradingJobAttempt)
                else previous == "SUCCEEDED"
            )
            if (
                obj in session.deleted
                or terminal
                or any(state.attrs[f].history.has_changes() for f in protected)
            ):
                raise ValueError("Grading job identity and completed history are immutable")
        if isinstance(obj, Run):
            state = inspect(obj)
            previous = (state.attrs.execution_mode.history.deleted or [obj.execution_mode])[0]
            if (
                state.attrs.execution_mode.history.has_changes()
                or previous == "background"
                and (
                    obj in session.deleted
                    or any(
                        state.attrs[f].history.has_changes()
                        for f in [
                            "id",
                            "tenant_id",
                            "created_at",
                            "assignment_id",
                            "rubric_version_id",
                            "idempotency_key",
                            "request_hash",
                            "provider",
                            "spend_cap_usd",
                            "execution_mode",
                        ]
                    )
                )
            ):
                raise ValueError("Background run inputs are immutable")
        if isinstance(obj, (IntakeBatch, IntakeAction)):
            raise ValueError("Intake history is immutable")
        if isinstance(obj, IntakeJob):
            old = inspect(obj).attrs.status.history.deleted
            previous = old[0] if old else obj.status
            protected = (
                "id",
                "created_at",
                "tenant_id",
                "batch_id",
                "client_key",
                "display_name",
                "pseudonym",
                "expected_size",
            )
            if (
                obj in session.deleted
                or previous == "SUCCEEDED"
                or (
                    (inspect(obj).attrs.file_id.history.deleted or [obj.file_id])[0] is not None
                    and any(
                        inspect(obj).attrs[f].history.has_changes()
                        for f in ("file_id", "content_sha256")
                    )
                )
                or any(inspect(obj).attrs[f].history.has_changes() for f in protected)
            ):
                raise ValueError("Intake source and completed jobs are immutable")
        if isinstance(obj, IntakeAttempt):
            old = inspect(obj).attrs.status.history.deleted
            previous = old[0] if old else obj.status
            protected = (
                "id",
                "created_at",
                "tenant_id",
                "job_id",
                "requested_by",
                "number",
                "lease_token",
            )
            if (
                obj in session.deleted
                or previous != "PROCESSING"
                or any(inspect(obj).attrs[f].history.has_changes() for f in protected)
            ):
                raise ValueError("Intake attempts are immutable after completion")
        if isinstance(obj, immutable):
            raise ValueError("Historical records are append-only")
        if isinstance(obj, TranscriptionRequest):
            old = inspect(obj).attrs.status.history.deleted
            previous = old[0] if old else obj.status
            protected = (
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
            )
            if (
                obj in session.deleted
                or previous != "STARTED"
                or any(inspect(obj).attrs[f].history.has_changes() for f in protected)
            ):
                raise ValueError("Transcription request history is immutable")
        if isinstance(obj, RubricAIRequest):
            old = inspect(obj).attrs.status.history.deleted
            previous = old[0] if old else obj.status
            protected = (
                "tenant_id",
                "import_id",
                "requested_by",
                "idempotency_key",
                "request_hash",
                "model",
                "spend_cap_usd",
                "created_at",
                "id",
            )
            if (
                obj in session.deleted
                or previous != "STARTED"
                or any(inspect(obj).attrs[f].history.has_changes() for f in protected)
            ):
                raise ValueError("Rubric AI request history is immutable")
        if isinstance(obj, ProviderCall):
            old = inspect(obj).attrs.status.history.deleted
            previous = old[0] if old else obj.status
            if obj in session.deleted or previous != "RESERVED":
                raise ValueError("Finished provider call records are immutable")
        if isinstance(obj, DocumentUpload):
            protected = (
                "tenant_id",
                "assignment_id",
                "rubric_version_id",
                "file_id",
                "idempotency_key",
                "request_hash",
                "extraction",
            )
            old = inspect(obj).attrs.state.history.deleted
            was_confirmed = old[0] == "CONFIRMED" if old else obj.state == "CONFIRMED"
            if (
                obj in session.deleted
                or was_confirmed
                or any(inspect(obj).attrs[f].history.has_changes() for f in protected)
            ):
                raise ValueError(
                    "Original document extraction and confirmed mappings are immutable"
                )
        if isinstance(obj, RubricVersion):
            old = inspect(obj).attrs.state.history.deleted
            if (old and old[0] == "APPROVED") or (not old and obj.state == "APPROVED"):
                raise ValueError("Approved rubric versions are immutable")
        if isinstance(obj, (Question, Criterion)):
            question = obj if isinstance(obj, Question) else session.get(Question, obj.question_id)
            if question is not None:
                rubric = session.get(RubricVersion, question.rubric_version_id)
                if rubric is not None and rubric.state == "APPROVED":
                    raise ValueError("Approved rubric criteria are immutable")
