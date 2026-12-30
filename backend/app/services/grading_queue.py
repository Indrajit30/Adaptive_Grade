"""Durable per-paper OFFLINE grading. This queue never dispatches provider requests."""

import hashlib
from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, text
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, require_course
from backend.app.models import (
    AnswerSegment,
    Assignment,
    File,
    GradingAction,
    GradingJob,
    GradingJobAttempt,
    RubricVersion,
    Run,
    RunSubmission,
    Submission,
)
from backend.app.services import workflow as flow
from backend.app.storage.local import LocalStorage

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}


def assert_offline(run):
    if run.execution_mode != "background" or run.provider != "fake":
        raise flow.WorkflowError(409, "This queue accepts background offline runs only")


def source_fingerprint(session, actor, submission, rubric):
    file = flow.scoped(session, actor, File, submission.file_id)
    segments = session.scalars(
        select(AnswerSegment)
        .where(
            AnswerSegment.tenant_id == actor.tenant_id,
            AnswerSegment.submission_id == submission.id,
        )
        .order_by(AnswerSegment.question_id)
    )
    return flow.digest(
        {
            "file_id": str(file.id),
            "sha256": file.sha256,
            "mime": file.mime,
            "rubric_id": str(rubric.id),
            "rubric_hash": rubric.content_hash,
            "submission_rubric": str(submission.rubric_version_id),
            "answers": [
                {
                    "question": str(s.question_id),
                    "text": s.text,
                    "status": s.answer_status,
                    "source": s.source,
                }
                for s in segments
            ],
        }
    )


def aggregate(statuses):
    counts = Counter(statuses)
    if counts["PROCESSING"]:
        return "GRADING"
    if counts["QUEUED"]:
        return "QUEUED"
    if counts["SUCCEEDED"] == sum(counts.values()) and counts:
        return "COMPLETED"
    if counts["SUCCEEDED"]:
        return "PARTIAL"
    if counts["FAILED"]:
        return "FAILED"
    return "CANCELLED"


def job_view(job, submission):
    return {
        "id": str(job.id),
        "submission_id": str(job.submission_id),
        "pseudonym": submission.pseudonym,
        "revision": job.revision,
        "status": job.status,
        "submission_status": submission.status,
        "attempt_count": job.attempt_count,
        "recovery_count": job.recovery_count,
        "error_code": job.error_code,
        "error_message": job.error_message,
    }


def run_view(session, run):
    rows = session.execute(
        select(GradingJob, Submission)
        .join(
            Submission,
            and_(
                Submission.tenant_id == GradingJob.tenant_id,
                Submission.id == GradingJob.submission_id,
            ),
        )
        .where(GradingJob.tenant_id == run.tenant_id, GradingJob.run_id == run.id)
        .order_by(GradingJob.created_at, GradingJob.id)
    ).all()
    counts = Counter(job.status for job, _ in rows)
    return {
        "id": str(run.id),
        "revision": run.revision,
        "status": aggregate(counts.elements()),
        "submission_ids": [str(job.submission_id) for job, _ in rows],
        "rubric_version_id": str(run.rubric_version_id),
        "mode": "background_offline",
        "provider": "fake",
        "simulated": True,
        "actual_cost_usd": "0.00",
        "reserved_cost_usd": "0.00",
        "unreconciled_calls": 0,
        "provider_call_count": 0,
        "cost_basis": "offline",
        "error_code": run.error_code,
        "counts": dict(counts),
        "finished": sum(counts[s] for s in TERMINAL),
        "jobs": [job_view(job, submission) for job, submission in rows],
        "worker_enabled": flow.get_settings().grading_worker_enabled,
    }


def ensure_new_run_allowed(session, actor, paper):
    existing = session.scalar(
        select(GradingJob.id)
        .where(
            GradingJob.tenant_id == actor.tenant_id,
            GradingJob.submission_id == paper.id,
        )
        .limit(1)
    )
    if existing:
        raise flow.WorkflowError(
            409, "Resume this paper from its saved grading run; retry or cancel there"
        )


def create_run(session, actor, assignment_id, data):
    if data.provider != "fake" or data.allow_live or data.content_authorized:
        raise flow.WorkflowError(422, "Background grading supports offline runs only")
    assignment = flow.assignment_access(session, actor, assignment_id, write=True)
    fingerprint = flow.digest(data.compatible_payload())
    existing = session.scalar(
        select(Run).where(
            Run.tenant_id == actor.tenant_id,
            Run.assignment_id == assignment.id,
            Run.idempotency_key == data.idempotency_key,
        )
    )
    if existing:
        if existing.request_hash != fingerprint or existing.execution_mode != "background":
            raise flow.WorkflowError(409, "Run key was used with different input")
        return run_view(session, existing)
    rubric = flow.rubric_access(session, actor, data.rubric_version_id)
    if rubric.assignment_id != assignment.id or rubric.state != "APPROVED":
        raise flow.WorkflowError(409, "Run requires this assignment's approved rubric")
    if len(set(data.submission_ids)) != len(data.submission_ids):
        raise flow.WorkflowError(422, "Duplicate submission IDs")
    if data.spend_cap_usd > min(assignment.budget_limit_usd, flow.get_settings().run_budget_usd):
        raise flow.WorkflowError(422, "Run cap exceeds configured budget")
    papers = [
        flow.submission_access(session, actor, i, write=True)
        for i in sorted(data.submission_ids, key=str)
    ]
    for paper in papers:
        if (
            paper.assignment_id != assignment.id
            or paper.rubric_version_id != rubric.id
            or paper.status not in {"READY", "FAILED"}
        ):
            raise flow.WorkflowError(
                409, "Submission must be ready/failed and pinned to the selected rubric"
            )
    for paper in papers:
        ensure_new_run_allowed(session, actor, paper)
    run = Run(
        tenant_id=actor.tenant_id,
        assignment_id=assignment.id,
        rubric_version_id=rubric.id,
        idempotency_key=data.idempotency_key,
        request_hash=fingerprint,
        spend_cap_usd=data.spend_cap_usd,
        provider="fake",
        execution_mode="background",
        status="QUEUED",
    )
    session.add(run)
    session.flush()
    for paper in papers:
        signature = source_fingerprint(session, actor, paper, rubric)
        paper.status = "GRADING"  # Reserve against another run while queued or processing.
        session.add(RunSubmission(tenant_id=actor.tenant_id, run_id=run.id, submission_id=paper.id))
        session.add(
            GradingJob(
                tenant_id=actor.tenant_id,
                run_id=run.id,
                submission_id=paper.id,
                requested_by=actor.user_id,
                source_fingerprint=signature,
            )
        )
    flow.audit(
        session,
        actor,
        "run.queued",
        run.id,
        "Queued local offline grading; human approval required",
        count=len(papers),
    )
    session.commit()
    return run_view(session, run)


def lock_run(session, actor, identifier):
    lookup = flow.scoped(session, actor, Run, identifier)
    assignment = flow.assignment_access(session, actor, lookup.assignment_id, write=True)
    row = session.scalar(
        select(Run)
        .where(Run.id == lookup.id, Run.tenant_id == actor.tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert_offline(row)
    return assignment, row


def lock_job(session, actor, identifier):
    lookup = flow.scoped(session, actor, GradingJob, identifier)
    assignment, run = lock_run(session, actor, lookup.run_id)
    job = session.scalar(
        select(GradingJob)
        .where(GradingJob.id == lookup.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    paper = flow.scoped(session, actor, Submission, job.submission_id, lock=True)
    return assignment, run, job, paper


def end_attempt(session, job, status, code=None):
    with session.no_autoflush:
        attempt = session.scalar(
            select(GradingJobAttempt).where(
                GradingJobAttempt.tenant_id == job.tenant_id,
                GradingJobAttempt.job_id == job.id,
                GradingJobAttempt.number == job.attempt_count,
            )
        )
    if attempt and attempt.status == "PROCESSING":
        attempt.status, attempt.error_code, attempt.finished_at = status, code, datetime.now(UTC)


def update_run(session, run):
    statuses = list(
        session.scalars(
            select(GradingJob.status).where(
                GradingJob.tenant_id == run.tenant_id,
                GradingJob.run_id == run.id,
            )
        )
    )
    run.status = aggregate(statuses)
    run.error_code = "PAPERS_FAILED" if "FAILED" in statuses else None
    run.revision += 1


def detail(session, actor, identifier):
    job = flow.scoped(session, actor, GradingJob, identifier)
    flow.run_access(session, actor, job.run_id)
    paper = flow.scoped(session, actor, Submission, job.submission_id)
    result = job_view(job, paper)
    attempts = session.scalars(
        select(GradingJobAttempt)
        .where(
            GradingJobAttempt.tenant_id == actor.tenant_id,
            GradingJobAttempt.job_id == job.id,
        )
        .order_by(GradingJobAttempt.number.desc())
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


def latest_run(session, paper):
    return session.scalar(
        select(RunSubmission.run_id)
        .where(
            RunSubmission.tenant_id == paper.tenant_id,
            RunSubmission.submission_id == paper.id,
        )
        .order_by(RunSubmission.created_at.desc(), RunSubmission.id.desc())
        .limit(1)
    )


def action(session, actor, identifier, data, *, whole_run=False):
    if whole_run:
        if data.action != "cancel":
            raise flow.WorkflowError(422, "Retry papers individually")
        _, run = lock_run(session, actor, identifier)
        jobs = list(
            session.scalars(
                select(GradingJob)
                .where(
                    GradingJob.tenant_id == actor.tenant_id,
                    GradingJob.run_id == run.id,
                )
                .order_by(GradingJob.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    else:
        _, run, job, _ = lock_job(session, actor, identifier)
        jobs = [job]
    fingerprint = flow.digest(
        {"job_id": None if whole_run else str(identifier), **data.model_dump(mode="json")}
    )
    old = session.scalar(
        select(GradingAction).where(
            GradingAction.tenant_id == actor.tenant_id,
            GradingAction.run_id == run.id,
            GradingAction.idempotency_key == data.idempotency_key,
        )
    )
    if old:
        if old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Action key was used for different options")
        return run_view(session, run) if whole_run else detail(session, actor, identifier)
    flow.check_revision(run.revision if whole_run else jobs[0].revision, data.expected_revision)
    changed = False
    for job in jobs:
        if data.action == "cancel" and job.status in {"SUCCEEDED", "CANCELLED"}:
            continue
        if data.action == "retry" and job.status not in {"FAILED", "CANCELLED"}:
            raise flow.WorkflowError(409, "Only failed/cancelled grading jobs can be retried")
        paper = flow.scoped(session, actor, Submission, job.submission_id, lock=True)
        if data.action == "retry":
            if paper.status not in {"READY", "FAILED"} or latest_run(session, paper) != run.id:
                raise flow.WorkflowError(409, "A newer run owns this paper; use that run instead")
            rubric = flow.scoped(session, actor, RubricVersion, run.rubric_version_id)
            if source_fingerprint(session, actor, paper, rubric) != job.source_fingerprint:
                raise flow.WorkflowError(409, "Pinned source or rubric changed")
            job.status, job.recovery_count, job.requested_by = "QUEUED", 0, actor.user_id
            job.error_code = job.error_message = None
            paper.status = "GRADING"
        else:
            end_attempt(session, job, "CANCELLED", "USER_CANCELLED")
            job.status, job.error_code, job.error_message = "CANCELLED", None, None
            job.lease_token = job.lease_until = None
            if latest_run(session, paper) == run.id and paper.status in {"GRADING", "FAILED"}:
                paper.status = "READY"
        job.lease_token = job.lease_until = None
        job.updated_at = datetime.now(UTC)
        changed = True
    if not changed:
        raise flow.WorkflowError(409, "No unfinished grading jobs to cancel")
    session.add(
        GradingAction(
            tenant_id=actor.tenant_id,
            run_id=run.id,
            job_id=None if whole_run else identifier,
            requested_by=actor.user_id,
            action=data.action,
            idempotency_key=data.idempotency_key,
            request_hash=fingerprint,
        )
    )
    flow.audit(
        session,
        actor,
        "grading." + data.action,
        run.id if whole_run else identifier,
        "User requested offline grading " + data.action,
    )
    session.flush()
    update_run(session, run)
    session.commit()
    return run_view(session, run) if whole_run else detail(session, actor, identifier)


def claim(engine, settings, *, now=None):
    now = now or datetime.now(UTC)
    with Session(engine) as session:
        if engine.dialect.name == "sqlite":
            session.execute(text("BEGIN IMMEDIATE"))
        job = session.scalar(
            select(GradingJob)
            .where(
                or_(
                    GradingJob.status == "QUEUED",
                    and_(GradingJob.status == "PROCESSING", GradingJob.lease_until <= now),
                )
            )
            .order_by(GradingJob.created_at, GradingJob.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if job is None:
            return None
        if job.status == "PROCESSING":
            end_attempt(session, job, "INTERRUPTED", "LEASE_EXPIRED")
            job.recovery_count += 1
        token = uuid4()
        job.status, job.lease_token = "PROCESSING", token
        job.lease_until = now + timedelta(seconds=settings.grading_lease_seconds)
        job.attempt_count += 1
        job.updated_at = now
        session.add(
            GradingJobAttempt(
                tenant_id=job.tenant_id,
                job_id=job.id,
                requested_by=job.requested_by,
                number=job.attempt_count,
                lease_token=token,
            )
        )
        flow.audit(
            session,
            Actor(job.tenant_id, job.requested_by),
            "grading.processing",
            job.id,
            "Worker claimed offline grading",
            attempt=job.attempt_count,
        )
        result = (job.id, token)
        session.commit()
        return result


def worker_rows(session, identifier):
    # Assignment -> run -> job -> submission is the mutation lock order. Claims lock jobs only.
    lookup = session.get(GradingJob, identifier)
    if lookup is None:
        return None
    original_run = session.get(Run, lookup.run_id)
    assignment = session.scalar(
        select(Assignment)
        .where(
            Assignment.id == original_run.assignment_id,
            Assignment.tenant_id == lookup.tenant_id,
        )
        .with_for_update()
    )
    run = session.scalar(
        select(Run)
        .where(Run.id == lookup.run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    job = session.scalar(
        select(GradingJob)
        .where(GradingJob.id == identifier)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    paper = session.scalar(
        select(Submission).where(Submission.id == job.submission_id).with_for_update()
    )
    return assignment, run, job, paper


def validate_inputs(session, actor, assignment, run, job, paper):
    assert_offline(run)
    require_course(session, actor, assignment.course_id, write=True)
    if assignment.status == "ARCHIVED":
        raise flow.WorkflowError(409, "Assignment is archived")
    if (
        paper.status != "GRADING"
        or paper.assignment_id != assignment.id
        or latest_run(session, paper) != run.id
    ):
        raise flow.WorkflowError(409, "This run no longer owns the paper")
    rubric = flow.scoped(session, actor, RubricVersion, run.rubric_version_id)
    if (
        rubric.state != "APPROVED"
        or source_fingerprint(session, actor, paper, rubric) != job.source_fingerprint
    ):
        raise flow.WorkflowError(409, "Pinned source or approved rubric is unavailable")
    file = flow.scoped(session, actor, File, paper.file_id)
    if file.course_id != assignment.course_id:
        raise flow.WorkflowError(409, "Source is outside this course")
    settings = flow.get_settings()
    content = LocalStorage(settings.storage_root, settings.max_upload_bytes).read(
        actor.tenant_id, assignment.course_id, file.storage_key
    )
    if len(content) != file.size_bytes or hashlib.sha256(content).hexdigest() != file.sha256:
        raise flow.WorkflowError(409, "Stored source integrity check failed")
    return rubric


def finish(engine, identifier, token, prepared=None, error=None):
    with Session(engine) as session:
        rows = worker_rows(session, identifier)
        if rows is None:
            return False
        assignment, run, job, paper = rows
        assert_offline(run)
        if job.status != "PROCESSING" or job.lease_token != token:
            return False
        actor = Actor(job.tenant_id, job.requested_by)
        if error is None:
            rubric = validate_inputs(session, actor, assignment, run, job, paper)
            flow.grade_submission(session, actor, run, paper, rubric, prepared=prepared)
        elif paper.status == "GRADING" and latest_run(session, paper) == run.id:
            paper.status = "FAILED"
        end_attempt(session, job, "FAILED" if error else "SUCCEEDED", error[0] if error else None)
        job.status = "FAILED" if error else "SUCCEEDED"
        job.error_code, job.error_message = error if error else (None, None)
        job.lease_token = job.lease_until = None
        job.updated_at = datetime.now(UTC)
        session.flush()
        update_run(session, run)
        flow.audit(
            session,
            actor,
            "grading.finished",
            job.id,
            "Offline paper grading " + job.status.lower(),
            error_code=job.error_code,
        )
        session.commit()
        return True


def work(engine, settings, identifier, token):
    prepared, error = None, None
    try:
        # Read and compute without holding write locks. Publication rechecks access and the lease.
        with Session(engine) as session:
            job = session.get(GradingJob, identifier)
            if job is None or job.status != "PROCESSING" or job.lease_token != token:
                return False
            if job.recovery_count > settings.grading_max_recoveries:
                error = ("RECOVERY_LIMIT", "Interrupted too often; retry this paper explicitly")
            else:
                actor = Actor(job.tenant_id, job.requested_by)
                run = flow.run_access(session, actor, job.run_id)
                assignment = flow.assignment_access(session, actor, run.assignment_id)
                paper = flow.scoped(session, actor, Submission, job.submission_id)
                rubric = validate_inputs(session, actor, assignment, run, job, paper)
                prepared = flow.grade_submission(
                    session, actor, run, paper, rubric, prepare_only=True
                )
    except (flow.WorkflowError, HTTPException):
        error = (
            "SOURCE_OR_ACCESS_UNAVAILABLE",
            "Check course access, source and pinned rubric before retrying",
        )
    except Exception:
        error = (
            "OFFLINE_GRADING_ERROR",
            "Offline grading failed; retry this paper after checking its source",
        )
    try:
        return finish(engine, identifier, token, prepared, error)
    except (flow.WorkflowError, HTTPException):
        return finish(
            engine,
            identifier,
            token,
            error=(
                "SOURCE_OR_ACCESS_UNAVAILABLE",
                "Course, source or pinned rubric changed before saving",
            ),
        )
    except Exception:
        # A failed publication transaction rolls all score writes back; other papers are untouched.
        return finish(
            engine,
            identifier,
            token,
            error=(
                "GRADE_PERSISTENCE_ERROR",
                "Grading results could not be saved; retry this paper",
            ),
        )


def process_one(engine, settings):
    task = claim(engine, settings)
    if task is None:
        return False
    work(engine, settings, *task)
    return True
