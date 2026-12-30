"""Durable batch PDF intake. Background work is local extraction only."""

import hashlib
from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, text
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.models import (
    DocumentUpload,
    File,
    IntakeAction,
    IntakeAttempt,
    IntakeBatch,
    IntakeJob,
    RubricVersion,
    Submission,
)
from backend.app.services import documents
from backend.app.services import workflow as flow
from backend.app.services.pdf_parser import run_pdf_worker
from backend.app.storage.local import LocalStorage


def batch_access(session, actor, identifier, *, write=False):
    row = flow.scoped(session, actor, IntakeBatch, identifier)
    flow.assignment_access(session, actor, row.assignment_id, write=write)
    return row


def job_access(session, actor, identifier, *, write=False):
    row = flow.scoped(session, actor, IntakeJob, identifier, lock=write)
    batch_access(session, actor, row.batch_id, write=write)
    return row


def create_batch(session, actor, assignment_id, data):
    flow.assignment_access(session, actor, assignment_id, write=True)
    settings = flow.get_settings()
    if any(file.size_bytes > settings.max_upload_bytes for file in data.files):
        raise flow.WorkflowError(413, "A PDF exceeds the per-file upload limit")
    if sum(file.size_bytes for file in data.files) > settings.intake_max_batch_bytes:
        raise flow.WorkflowError(413, "Batch exceeds the total upload limit")
    fingerprint = flow.digest(data.model_dump(mode="json"))
    old = session.scalar(
        select(IntakeBatch).where(
            IntakeBatch.tenant_id == actor.tenant_id,
            IntakeBatch.assignment_id == assignment_id,
            IntakeBatch.idempotency_key == data.idempotency_key,
        )
    )
    if old:
        if old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Batch key was used with a different manifest")
        return view(session, actor, old)
    rubric = flow.rubric_access(session, actor, data.rubric_version_id)
    if rubric.assignment_id != assignment_id or rubric.state != "APPROVED":
        raise flow.WorkflowError(409, "Select an approved rubric for this assignment")
    row = IntakeBatch(
        tenant_id=actor.tenant_id,
        assignment_id=assignment_id,
        rubric_version_id=rubric.id,
        requested_by=actor.user_id,
        idempotency_key=data.idempotency_key,
        request_hash=fingerprint,
    )
    session.add(row)
    session.flush()
    for item in data.files:
        session.add(
            IntakeJob(
                tenant_id=actor.tenant_id,
                batch_id=row.id,
                requested_by=actor.user_id,
                client_key=item.client_key,
                display_name=item.display_name,
                pseudonym=item.pseudonym,
                expected_size=item.size_bytes,
            )
        )
    flow.audit(
        session,
        actor,
        "intake.created",
        row.id,
        "Created PDF batch; each paper requires source confirmation",
        count=len(data.files),
    )
    session.commit()
    return view(session, actor, row)


def stage(status, document_state, submission_status):
    if status != "SUCCEEDED":
        return status
    if document_state != "CONFIRMED":
        return "REVIEW_REQUIRED"
    return {
        "READY": "READY_FOR_GRADING",
        "GRADING": "PROCESSING",
        "REVIEW_REQUIRED": "REVIEW_REQUIRED",
        "READY_FOR_APPROVAL": "REVIEW_REQUIRED",
        "APPROVED": "APPROVED",
        "EXPORTED": "EXPORTED",
        "FAILED": "GRADING_FAILED",
    }.get(submission_status, "READY_FOR_GRADING")


def rows_for(session, actor, batch_id):
    # Select only status metadata: extraction text/images must not be fetched for polling.
    return session.execute(
        select(
            IntakeJob,
            DocumentUpload.state,
            DocumentUpload.submission_id,
            Submission.status,
            Submission.pseudonym,
        )
        .outerjoin(
            DocumentUpload,
            and_(
                DocumentUpload.tenant_id == IntakeJob.tenant_id,
                DocumentUpload.id == IntakeJob.document_id,
            ),
        )
        .outerjoin(
            Submission,
            and_(
                Submission.tenant_id == DocumentUpload.tenant_id,
                Submission.id == DocumentUpload.submission_id,
            ),
        )
        .where(IntakeJob.tenant_id == actor.tenant_id, IntakeJob.batch_id == batch_id)
        .order_by(IntakeJob.created_at, IntakeJob.id)
    ).all()


def job_view(row):
    job, document_state, submission_id, submission_status, pseudonym = row
    current = stage(job.status, document_state, submission_status)
    return {
        "id": str(job.id),
        "client_key": str(job.client_key),
        "display_name": job.display_name,
        "pseudonym": pseudonym or job.pseudonym,
        "expected_size": job.expected_size,
        "revision": job.revision,
        "status": job.status,
        "stage": current,
        "review_stage": "mapping"
        if job.status == "SUCCEEDED" and document_state != "CONFIRMED"
        else "grading",
        "document_id": str(job.document_id) if job.document_id else None,
        "submission_id": str(submission_id) if submission_id else None,
        "attempt_count": job.attempt_count,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "lease_until": job.lease_until.isoformat() if job.lease_until else None,
    }


def view(session, actor, batch):
    jobs = [job_view(row) for row in rows_for(session, actor, batch.id)]
    counts = Counter(job["stage"] for job in jobs)
    if counts["PROCESSING"]:
        status = "PROCESSING"
    elif counts["QUEUED"]:
        status = "QUEUED"
    elif counts["AWAITING_UPLOAD"]:
        status = "AWAITING_UPLOAD"
    elif counts["FAILED"] or counts["GRADING_FAILED"]:
        status = "ATTENTION_REQUIRED"
    elif counts["REVIEW_REQUIRED"]:
        status = "REVIEW_REQUIRED"
    elif counts["READY_FOR_GRADING"]:
        status = "READY_FOR_GRADING"
    else:
        status = "COMPLETE"
    return {
        "id": str(batch.id),
        "assignment_id": str(batch.assignment_id),
        "rubric_version_id": str(batch.rubric_version_id),
        "created_at": batch.created_at.isoformat(),
        "status": status,
        "counts": dict(counts),
        "jobs": jobs,
        "extraction_finished": sum(
            job["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"} for job in jobs
        ),
        "worker_enabled": flow.get_settings().intake_worker_enabled,
    }


def detail(session, actor, identifier):
    row = job_access(session, actor, identifier)
    result = next(
        job_view(data) for data in rows_for(session, actor, row.batch_id) if data[0].id == row.id
    )
    attempts = session.scalars(
        select(IntakeAttempt)
        .where(IntakeAttempt.tenant_id == actor.tenant_id, IntakeAttempt.job_id == row.id)
        .order_by(IntakeAttempt.number.desc())
        .limit(100)
    )
    result["attempts"] = [
        {
            "number": a.number,
            "status": a.status,
            "error_code": a.error_code,
            "created_at": a.created_at.isoformat(),
            "finished_at": a.finished_at.isoformat() if a.finished_at else None,
        }
        for a in attempts
    ]
    return result


def fail_upload(session, actor, identifier, code, message, status=422):
    row = job_access(session, actor, identifier, write=True)
    if row.status == "AWAITING_UPLOAD":
        row.status = "FAILED"
        row.error_code = code
        row.error_message = message
        row.updated_at = datetime.now(UTC)
        flow.audit(session, actor, "intake.upload_failed", row.id, message, error_code=code)
        session.commit()
    raise flow.WorkflowError(status, message)


def upload(session, actor, identifier, content):
    row = job_access(session, actor, identifier, write=True)
    settings = flow.get_settings()
    sha = hashlib.sha256(content).hexdigest()
    if row.file_id:
        if row.content_sha256 != sha:
            raise flow.WorkflowError(409, "This job already has a different immutable PDF")
        return detail(session, actor, row.id)
    if row.status != "AWAITING_UPLOAD":
        raise flow.WorkflowError(409, "Retry this job before uploading its PDF")
    if len(content) > settings.max_upload_bytes:
        return fail_upload(
            session, actor, row.id, "UPLOAD_LIMIT", "PDF exceeds the upload limit", 413
        )
    if len(content) != row.expected_size:
        return fail_upload(
            session, actor, row.id, "SIZE_MISMATCH", "PDF size does not match this batch item"
        )
    if not content.startswith(b"%PDF-"):
        return fail_upload(
            session, actor, row.id, "INVALID_PDF", "Upload a PDF with valid magic bytes", 415
        )
    batch = batch_access(session, actor, row.batch_id)
    assignment = flow.assignment_access(session, actor, batch.assignment_id, write=True)
    saved = LocalStorage(settings.storage_root, settings.max_upload_bytes).put(
        actor.tenant_id, assignment.course_id, content
    )
    file = File(
        tenant_id=actor.tenant_id,
        course_id=assignment.course_id,
        storage_key=saved.key,
        mime="application/pdf",
        sha256=saved.sha256,
        size_bytes=saved.size_bytes,
    )
    session.add(file)
    session.flush()
    row.file_id = file.id
    row.content_sha256 = sha
    row.status = "QUEUED"
    row.requested_by = actor.user_id
    row.error_code = row.error_message = None
    row.updated_at = datetime.now(UTC)
    flow.audit(
        session,
        actor,
        "intake.uploaded",
        row.id,
        "Private PDF stored for queued local extraction",
        sha256=sha,
    )
    session.commit()
    return detail(session, actor, row.id)


def end_attempt(session, job, status, code=None):
    with session.no_autoflush:
        attempt = session.scalar(
            select(IntakeAttempt).where(
                IntakeAttempt.tenant_id == job.tenant_id,
                IntakeAttempt.job_id == job.id,
                IntakeAttempt.number == job.attempt_count,
            )
        )
    if attempt and attempt.status == "PROCESSING":
        attempt.status = status
        attempt.error_code = code
        attempt.finished_at = datetime.now(UTC)


def action(session, actor, identifier, data):
    row = job_access(session, actor, identifier, write=True)
    fingerprint = flow.digest(data.model_dump(mode="json"))
    old = session.scalar(
        select(IntakeAction).where(
            IntakeAction.tenant_id == actor.tenant_id,
            IntakeAction.job_id == row.id,
            IntakeAction.idempotency_key == data.idempotency_key,
        )
    )
    if old:
        if old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Action key was used for different options")
        return detail(session, actor, row.id)
    flow.check_revision(row.revision, data.expected_revision)
    if data.action == "retry":
        if row.status not in {"FAILED", "CANCELLED"}:
            raise flow.WorkflowError(409, "Only failed/cancelled intake jobs can be retried")
        row.status = "QUEUED" if row.file_id else "AWAITING_UPLOAD"
        row.recovery_count = 0
        row.requested_by = actor.user_id
        row.error_code = row.error_message = None
    else:
        if row.status in {"SUCCEEDED", "CANCELLED"}:
            raise flow.WorkflowError(409, "Only unfinished intake jobs can be cancelled")
        end_attempt(session, row, "CANCELLED", "USER_CANCELLED")
        row.status = "CANCELLED"
    row.lease_token = row.lease_until = None
    row.updated_at = datetime.now(UTC)
    session.add(
        IntakeAction(
            tenant_id=actor.tenant_id,
            job_id=row.id,
            requested_by=actor.user_id,
            action=data.action,
            idempotency_key=data.idempotency_key,
            request_hash=fingerprint,
        )
    )
    flow.audit(
        session, actor, "intake." + data.action, row.id, "User requested intake " + data.action
    )
    session.commit()
    return detail(session, actor, row.id)


def claim(engine, settings, *, now=None):
    now = now or datetime.now(UTC)
    while True:
        with Session(engine) as session:
            if engine.dialect.name == "sqlite":
                session.execute(text("BEGIN IMMEDIATE"))
            row = session.scalar(
                select(IntakeJob)
                .where(
                    or_(
                        IntakeJob.status == "QUEUED",
                        and_(IntakeJob.status == "PROCESSING", IntakeJob.lease_until <= now),
                    )
                )
                .order_by(IntakeJob.created_at, IntakeJob.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if row is None:
                return None
            actor = Actor(row.tenant_id, row.requested_by)
            if row.status == "PROCESSING":
                end_attempt(session, row, "INTERRUPTED", "LEASE_EXPIRED")
                row.recovery_count += 1
                if row.recovery_count > settings.intake_max_recoveries:
                    row.status = "FAILED"
                    row.lease_token = row.lease_until = None
                    row.error_code = "RECOVERY_LIMIT"
                    row.error_message = "Interrupted too often; retry extraction explicitly"
                    row.updated_at = now
                    flow.audit(
                        session, actor, "intake.recovery_limit", row.id, "Recovery limit reached"
                    )
                    session.commit()
                    continue
            token = uuid4()
            row.status = "PROCESSING"
            row.lease_token = token
            row.lease_until = now + timedelta(seconds=settings.intake_lease_seconds)
            row.attempt_count += 1
            row.updated_at = now
            row.error_code = row.error_message = None
            session.add(
                IntakeAttempt(
                    tenant_id=row.tenant_id,
                    job_id=row.id,
                    requested_by=row.requested_by,
                    number=row.attempt_count,
                    lease_token=token,
                )
            )
            flow.audit(
                session,
                actor,
                "intake.processing",
                row.id,
                "Worker claimed local extraction",
                attempt=row.attempt_count,
            )
            result = (row.id, token)
            session.commit()
            return result


def work(engine, settings, identifier, token):
    error = None
    extraction = None
    try:
        with Session(engine) as session:
            row = session.get(IntakeJob, identifier)
            if row is None or row.status != "PROCESSING" or row.lease_token != token:
                return False
            actor = Actor(row.tenant_id, row.requested_by)
            batch = batch_access(session, actor, row.batch_id, write=True)
            assignment = flow.assignment_access(session, actor, batch.assignment_id, write=True)
            file = flow.scoped(session, actor, File, row.file_id)
            content = LocalStorage(settings.storage_root, settings.max_upload_bytes).read(
                actor.tenant_id, assignment.course_id, file.storage_key
            )
            if (
                len(content) != file.size_bytes
                or hashlib.sha256(content).hexdigest() != row.content_sha256
                or file.sha256 != row.content_sha256
            ):
                raise flow.WorkflowError(409, "Stored PDF integrity check failed")
        # No database transaction/row lock is held while the bounded parser runs.
        extraction = run_pdf_worker(content, settings)
    except (flow.WorkflowError, HTTPException) as exc:
        error = (
            ("SOURCE_UNAVAILABLE", "Source or course access is unavailable")
            if getattr(exc, "status_code", getattr(exc, "status", None)) == 404
            else (
                "PDF_PROCESSING_FAILED",
                str(getattr(exc, "message", "PDF extraction could not finish"))[:300],
            )
        )
    except Exception:
        error = ("EXTRACTION_ERROR", "Extraction failed; retry the same uploaded source")
    with Session(engine) as session:
        row = session.scalar(select(IntakeJob).where(IntakeJob.id == identifier).with_for_update())
        if row is None or row.status != "PROCESSING" or row.lease_token != token:
            return False
        actor = Actor(row.tenant_id, row.requested_by)
        if error is None:
            try:
                batch = batch_access(session, actor, row.batch_id, write=True)
                assignment = flow.assignment_access(session, actor, batch.assignment_id, write=True)
                rubric = flow.scoped(session, actor, RubricVersion, batch.rubric_version_id)
                if rubric.state != "APPROVED" or rubric.assignment_id != assignment.id:
                    raise flow.WorkflowError(409, "Pinned rubric is unavailable")
                file = flow.scoped(session, actor, File, row.file_id)
                document = documents.record_extraction(
                    session,
                    actor,
                    assignment,
                    rubric,
                    file,
                    extraction,
                    "intake:" + str(row.id),
                    row.content_sha256,
                )
                row.document_id = document.id
            except (flow.WorkflowError, HTTPException):
                error = ("ACCESS_UNAVAILABLE", "Course, assignment or pinned rubric is unavailable")
        row.status = "FAILED" if error else "SUCCEEDED"
        row.error_code, row.error_message = error if error else (None, None)
        end_attempt(session, row, row.status, row.error_code)
        row.lease_token = row.lease_until = None
        row.updated_at = datetime.now(UTC)
        flow.audit(
            session,
            actor,
            "intake.finished",
            row.id,
            "Local extraction " + row.status.lower(),
            error_code=row.error_code,
        )
        session.commit()
        return True


def process_one(engine, settings):
    claimed = claim(engine, settings)
    if claimed is None:
        return False
    work(engine, settings, *claimed)
    return True
