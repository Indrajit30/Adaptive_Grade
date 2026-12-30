"""Revision-checked workspace edits; removal preserves grading and billing history."""

from datetime import UTC, datetime

from sqlalchemy import select

from backend.app.api.dependencies import require_course
from backend.app.models import (
    Assignment,
    AutomaticExam,
    DocumentUpload,
    GradingJob,
    IntakeBatch,
    IntakeJob,
    Membership,
    RecognitionJob,
    RubricVersion,
    Run,
    Submission,
)
from backend.app.services import workflow as flow


def course_admin(session, actor, identifier):
    course = require_course(session, actor, identifier, write=True)
    role = session.scalar(
        select(Membership.role).where(
            Membership.tenant_id == actor.tenant_id,
            Membership.course_id == course.id,
            Membership.user_id == actor.user_id,
        )
    )
    if course.owner_id != actor.user_id and role not in {"owner", "instructor"}:
        raise flow.WorkflowError(403, "Only a course owner or instructor can manage this course")
    return course


def ensure_idle(session, actor, assignment_ids):
    docs = select(DocumentUpload.id).where(
        DocumentUpload.tenant_id == actor.tenant_id,
        DocumentUpload.assignment_id.in_(assignment_ids),
    )
    papers = select(Submission.id).where(
        Submission.tenant_id == actor.tenant_id,
        Submission.assignment_id.in_(assignment_ids),
    )
    batches = select(IntakeBatch.id).where(
        IntakeBatch.tenant_id == actor.tenant_id,
        IntakeBatch.assignment_id.in_(assignment_ids),
    )
    checks = (
        (Run, Run.assignment_id.in_(assignment_ids), ("PENDING", "QUEUED", "GRADING")),
        (AutomaticExam, AutomaticExam.document_id.in_(docs), ("QUEUED", "READING", "GRADING")),
        (RecognitionJob, RecognitionJob.document_id.in_(docs), ("QUEUED", "PROCESSING")),
        (GradingJob, GradingJob.submission_id.in_(papers), ("QUEUED", "PROCESSING")),
        (IntakeJob, IntakeJob.batch_id.in_(batches), ("QUEUED", "PROCESSING")),
    )
    for model, condition, statuses in checks:
        if session.scalar(
            select(model.id)
            .where(
                model.tenant_id == actor.tenant_id,
                condition,
                model.status.in_(statuses),
            )
            .limit(1)
        ):
            raise flow.WorkflowError(409, "Wait for reading and grading to finish before deleting.")


def edit_course(session, actor, identifier, data):
    row = course_admin(session, actor, identifier)
    flow.check_revision(row.revision, data.expected_revision)
    row.title = data.title.strip()
    flow.audit(session, actor, "course.renamed", row.id, "Course renamed")
    session.commit()
    return {"id": str(row.id), "title": row.title, "revision": row.revision}


def edit_assignment(session, actor, identifier, data):
    row = flow.assignment_access(session, actor, identifier, write=True, instructor=True)
    flow.check_revision(row.revision, data.expected_revision)
    if data.title is None and data.max_points is None:
        raise flow.WorkflowError(422, "Provide a name or total marks")
    if data.max_points is not None and data.max_points != row.max_points:
        approved = session.scalar(
            select(RubricVersion.id)
            .where(
                RubricVersion.assignment_id == row.id,
                RubricVersion.state == "APPROVED",
            )
            .limit(1)
        )
        papers = session.scalar(
            select(Submission.id)
            .where(
                Submission.assignment_id == row.id,
            )
            .limit(1)
        )
        if approved or papers:
            raise flow.WorkflowError(
                409,
                "Total marks are fixed once a rubric is saved. "
                "Start a new assignment or exam for a different total.",
            )
        row.max_points = data.max_points
    if data.title is not None:
        row.title = data.title.strip()
    flow.audit(session, actor, "assignment.updated", row.id, "Assessment details updated")
    session.commit()
    return flow.assignment_view(row)


def remove(session, actor, identifier, data, *, course=False):
    row = (
        course_admin(session, actor, identifier)
        if course
        else flow.assignment_access(
            session,
            actor,
            identifier,
            write=True,
            instructor=True,
        )
    )
    flow.check_revision(row.revision, data.expected_revision)
    if data.confirmed is not True:
        raise flow.WorkflowError(422, "Confirm deletion first")
    ids = (
        select(Assignment.id).where(
            Assignment.tenant_id == actor.tenant_id,
            Assignment.course_id == row.id,
        )
        if course
        else [row.id]
    )
    ensure_idle(session, actor, ids)
    row.deleted_at = datetime.now(UTC)
    flow.audit(
        session,
        actor,
        "course.removed" if course else "assignment.removed",
        row.id,
        "Confirmed removal from workspace; history and costs retained",
    )
    session.commit()
    return {"id": str(row.id), "deleted": True}
