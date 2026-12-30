"""Approved grading services. Every public operation authorizes its scope."""

import csv
import hashlib
import io
import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, require_course
from backend.app.config import get_settings
from backend.app.domain.grading import Evidence
from backend.app.domain.requests import (
    AssignmentCreate,
    CourseCreate,
    ReviewResolve,
    RunCreate,
    SubmissionCreate,
    TypedAnswer,
)
from backend.app.domain.rubric import AnswerStatus, Rubric, validate_points
from backend.app.graders.deterministic import DeterministicGrader, unresolved
from backend.app.graders.math_verifier import VERSION as MATH_VERSION
from backend.app.graders.math_verifier import AnswerContext, cross_check
from backend.app.graders.math_verifier import verify as verify_math
from backend.app.models import (
    AnswerSegment,
    Assignment,
    Attempt,
    AuditEvent,
    Course,
    Criterion,
    CriterionScore,
    Decision,
    DocumentUpload,
    Export,
    File,
    Membership,
    Question,
    Review,
    RubricVersion,
    Run,
    RunSubmission,
    Submission,
    User,
)
from backend.app.providers.cascaded_text_grader import CascadedTextGrader
from backend.app.providers.fake import FakeTextGrader
from backend.app.providers.openai_grader import PROMPT_VERSION
from backend.app.services import budget
from backend.app.services.grading_policy import model_profile
from backend.app.storage.local import LocalStorage


class WorkflowError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def audit(session: Session, actor: Actor, action: str, subject: UUID, reason: str, **details):
    session.add(
        AuditEvent(
            tenant_id=actor.tenant_id,
            actor_id=actor.user_id,
            action=action,
            subject_id=subject,
            reason=reason,
            details=details,
        )
    )


def scoped(session: Session, actor: Actor, model, identifier: UUID, *, lock=False):
    query = select(model).where(model.id == identifier, model.tenant_id == actor.tenant_id)
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise WorkflowError(404, "Resource not found")
    return row


def assignment_access(session, actor, assignment_id, *, write=False, instructor=False):
    assignment = scoped(session, actor, Assignment, assignment_id, lock=write)
    if assignment.deleted_at is not None:
        raise WorkflowError(404, "Assignment not found")
    course = require_course(session, actor, assignment.course_id, write=write or instructor)
    if instructor and course.owner_id != actor.user_id:
        role = session.scalar(
            select(Membership.role).where(
                Membership.tenant_id == actor.tenant_id,
                Membership.user_id == actor.user_id,
                Membership.course_id == course.id,
            )
        )
        if role not in {"owner", "instructor"}:
            raise WorkflowError(403, "Instructor approval is required")
    if write and assignment.status == "ARCHIVED":
        raise WorkflowError(409, "Assignment is archived")
    return assignment


def rubric_access(session, actor, rubric_id, *, write=False, instructor=False):
    row = scoped(session, actor, RubricVersion, rubric_id, lock=write)
    assignment_access(session, actor, row.assignment_id, write=write, instructor=instructor)
    return row


def submission_access(session, actor, submission_id, *, write=False, instructor=False):
    row = scoped(session, actor, Submission, submission_id)
    # Keep the same assignment-before-submission lock order as background publication.
    assignment_access(session, actor, row.assignment_id, write=write, instructor=instructor)
    from backend.app.services.paper_archives import contains

    if contains(session, actor.tenant_id, submission_id=row.id):
        raise WorkflowError(404, "Paper not found")
    if write:
        row = session.scalar(
            select(Submission)
            .where(Submission.id == submission_id, Submission.tenant_id == actor.tenant_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    return row


def run_access(session, actor, run_id, *, instructor=False):
    row = scoped(session, actor, Run, run_id)
    assignment_access(session, actor, row.assignment_id, instructor=instructor)
    return row


def check_revision(actual: int, expected: int):
    if actual != expected:
        raise WorkflowError(409, "Stale revision; reload before saving")


def create_course(session, actor, data: CourseCreate):
    scoped(session, actor, User, actor.user_id)
    row = Course(tenant_id=actor.tenant_id, owner_id=actor.user_id, title=data.title.strip())
    session.add(row)
    session.flush()
    audit(session, actor, "course.created", row.id, "Course added by its owner")
    session.commit()
    return {"id": str(row.id), "title": row.title, "revision": row.revision}


def assignment_view(row):
    return {
        "id": str(row.id),
        "course_id": str(row.course_id),
        "title": row.title,
        "kind": row.kind,
        "revision": row.revision,
        "status": row.status,
        "max_points": str(row.max_points),
        "budget_limit_usd": str(row.budget_limit_usd),
        "run_budget_limit_usd": str(min(row.budget_limit_usd, get_settings().run_budget_usd)),
        "live_grading_enabled": get_settings().live_api_enabled,
        "automatic_grading_supported": get_settings().live_api_enabled
        and get_settings().vision_transcription_enabled
        and get_settings().llm_provider == "openai"
        and not get_settings().recovery_read_only,
        "visual_grading_supported": get_settings().live_api_enabled
        and get_settings().vision_transcription_enabled,
        "math_verification_supported": True,
        "batch_intake_supported": True,
        "background_grading_supported": True,
        "local_backup_supported": not get_settings().recovery_read_only,
        "recovery_read_only": get_settings().recovery_read_only,
        "recovery_copy_id": str(get_settings().recovery_copy_id)
        if get_settings().recovery_copy_id
        else None,
        "grading_worker_enabled": get_settings().grading_worker_enabled,
        "intake_worker_enabled": get_settings().intake_worker_enabled,
        "max_upload_bytes": get_settings().max_upload_bytes,
        "intake_max_batch_bytes": get_settings().intake_max_batch_bytes,
        "openai_model": get_settings().openai_model,
    }


def rubric_view(row):
    return {
        "id": str(row.id),
        "version_no": row.version_no,
        "revision": row.revision,
        "state": row.state,
        "rubric": row.content,
        "content_hash": row.content_hash,
    }


def submission_view(row, session=None):
    from backend.app.services.paper_labels import submission_name

    return {
        "id": str(row.id),
        "pseudonym": submission_name(session, row) if session is not None else row.pseudonym,
        "status": row.status,
        "revision": row.lock_version,
        "rubric_version_id": str(row.rubric_version_id),
        "approved_by": str(row.approved_by) if row.approved_by else None,
    }


def create_assignment(session, actor, data: AssignmentCreate):
    require_course(session, actor, data.course_id, write=True)
    row = Assignment(
        tenant_id=actor.tenant_id,
        course_id=data.course_id,
        title=data.title,
        kind=data.kind,
        max_points=data.max_points,
        budget_limit_usd=data.budget_limit_usd,
    )
    session.add(row)
    session.flush()
    audit(session, actor, "assignment.created", row.id, "Created typed demo assignment")
    session.commit()
    return assignment_view(row)


def sync_questions(session, row: RubricVersion, rubric: Rubric):
    existing = list(
        session.scalars(
            select(Question).where(
                Question.tenant_id == row.tenant_id,
                Question.rubric_version_id == row.id,
            )
        )
    )
    for question in existing:
        for criterion in session.scalars(
            select(Criterion).where(
                Criterion.tenant_id == row.tenant_id,
                Criterion.question_id == question.id,
            )
        ):
            session.delete(criterion)
        session.delete(question)
    session.flush()
    for question in rubric.questions:
        record = Question(
            tenant_id=row.tenant_id,
            rubric_version_id=row.id,
            external_id=question.id,
            question_type=question.type,
            max_points=question.max_points,
            rules=question.model_dump(mode="json"),
        )
        session.add(record)
        session.flush()
        for criterion in question.criteria:
            session.add(
                Criterion(
                    tenant_id=row.tenant_id,
                    question_id=record.id,
                    external_id=criterion.id,
                    description=criterion.description,
                    max_points=criterion.max_points,
                    increment=criterion.increment,
                )
            )
    session.flush()


def create_rubric(session, actor, assignment_id, rubric: Rubric):
    from backend.app.services.rubric_imports import validate_source

    assignment = assignment_access(session, actor, assignment_id, write=True)
    validate_source(session, actor, assignment_id, rubric)
    number = (
        session.scalar(
            select(func.max(RubricVersion.version_no)).where(
                RubricVersion.tenant_id == actor.tenant_id,
                RubricVersion.assignment_id == assignment.id,
            )
        )
        or 0
    )
    row = RubricVersion(
        tenant_id=actor.tenant_id,
        assignment_id=assignment.id,
        version_no=number + 1,
        content=rubric.model_dump(mode="json"),
        content_hash=digest(rubric.model_dump(mode="json")),
    )
    session.add(row)
    session.flush()
    sync_questions(session, row, rubric)
    assignment.status = "RUBRIC_REVIEW"
    audit(session, actor, "rubric.created", row.id, "Created draft rubric", version=number + 1)
    session.commit()
    return rubric_view(row)


def edit_rubric(session, actor, rubric_id, expected_revision, rubric: Rubric):
    row = rubric_access(session, actor, rubric_id, write=True)
    check_revision(row.revision, expected_revision)
    if row.state != "DRAFT":
        raise WorkflowError(409, "Approved rubric is locked; create a new draft version")
    from backend.app.services.rubric_imports import validate_source

    validate_source(session, actor, row.assignment_id, rubric)
    original = row.content.get("source")
    if original and (
        rubric.source is None
        or str(rubric.source.document_id) != original["document_id"]
        or rubric.source.sha256 != original["sha256"]
        or str(rubric.source.ai_request_id) != str(original.get("ai_request_id"))
    ):
        raise WorkflowError(
            422, "Keep the original marking-scheme source; create a new draft to replace it"
        )
    sync_questions(session, row, rubric)
    row.content = rubric.model_dump(mode="json")
    row.content_hash = digest(row.content)
    # Explicit revision increment also covers saves with identical content.
    row.revision += 1
    audit(session, actor, "rubric.edited", row.id, "Updated draft", hash=row.content_hash)
    session.commit()
    return rubric_view(row)


def approve_rubric(session, actor, rubric_id, expected_revision, *, automatic_input=False):
    row = rubric_access(session, actor, rubric_id, write=True, instructor=True)
    check_revision(row.revision, expected_revision)
    if row.state != "DRAFT":
        raise WorkflowError(409, "Rubric is already approved")
    assignment = assignment_access(session, actor, row.assignment_id, write=True)
    rubric = Rubric.model_validate(row.content)
    from backend.app.services.rubric_imports import validate_source

    validate_source(session, actor, row.assignment_id, rubric, approving=True)
    rubric.require_approvable(assignment.max_points, uploaded_for_automatic_grading=automatic_input)
    row.state, row.approved_by, row.approved_at = "APPROVED", actor.user_id, datetime.now(UTC)
    assignment.status = "APPROVED"
    audit(
        session,
        actor,
        "rubric.approved",
        row.id,
        "User selected uploaded rubric for automatic draft grading; source not human-checked"
        if automatic_input
        else "Instructor approved rubric",
        hash=row.content_hash,
    )
    session.commit()
    return rubric_view(row)


def add_submission(
    session,
    actor,
    assignment_id,
    data: SubmissionCreate,
    *,
    source_document=None,
    source_references=None,
    automatic_mapping=False,
):
    assignment = assignment_access(session, actor, assignment_id, write=True)
    payload = data.model_dump(mode="json")
    if source_document is not None:
        payload = {
            "submission": payload,
            "document_id": str(source_document.id),
            "source": source_references,
        }
    request_hash = digest(payload)
    existing = session.scalar(
        select(Submission).where(
            Submission.tenant_id == actor.tenant_id,
            Submission.assignment_id == assignment.id,
            Submission.idempotency_key == data.idempotency_key,
        )
    )
    if existing:
        if existing.request_hash != request_hash:
            raise WorkflowError(409, "Idempotency key was used with different input")
        return submission_view(existing)
    rubric_row = session.scalar(
        select(RubricVersion)
        .where(
            RubricVersion.tenant_id == actor.tenant_id,
            RubricVersion.assignment_id == assignment.id,
            RubricVersion.state == "APPROVED",
        )
        .order_by(RubricVersion.version_no.desc())
    )
    if source_document is not None:
        if (
            source_document.assignment_id != assignment.id
            or source_document.tenant_id != actor.tenant_id
        ):
            raise WorkflowError(404, "Source document not found")
        rubric_row = scoped(session, actor, RubricVersion, source_document.rubric_version_id)
    if rubric_row is None or rubric_row.state != "APPROVED":
        raise WorkflowError(409, "Approve a rubric before adding submissions")
    questions = list(
        session.scalars(
            select(Question).where(
                Question.tenant_id == actor.tenant_id,
                Question.rubric_version_id == rubric_row.id,
            )
        )
    )
    answers = {a.question_id: a for a in data.answers}
    if len(answers) != len(data.answers) or not set(answers).issubset(
        {q.external_id for q in questions}
    ):
        raise WorkflowError(422, "Duplicate or unknown question IDs")
    version = (
        session.scalar(
            select(func.max(Submission.revision)).where(
                Submission.tenant_id == actor.tenant_id,
                Submission.assignment_id == assignment.id,
                Submission.pseudonym == data.pseudonym,
            )
        )
        or 0
    )
    settings = get_settings()
    if source_document is not None:
        file = scoped(session, actor, File, source_document.file_id)
    else:
        content = json.dumps(
            {"answers": [a.model_dump(mode="json") for a in data.answers]}
        ).encode()
        saved = LocalStorage(settings.storage_root, settings.max_upload_bytes).put(
            actor.tenant_id,
            assignment.course_id,
            content,
        )
        file = File(
            tenant_id=actor.tenant_id,
            course_id=assignment.course_id,
            storage_key=saved.key,
            mime="application/json",
            sha256=saved.sha256,
            size_bytes=saved.size_bytes,
        )
        session.add(file)
        session.flush()
    row = Submission(
        tenant_id=actor.tenant_id,
        assignment_id=assignment.id,
        rubric_version_id=rubric_row.id,
        file_id=file.id,
        pseudonym=data.pseudonym,
        revision=version + 1,
        status="READY",
        idempotency_key=data.idempotency_key,
        request_hash=request_hash,
    )
    session.add(row)
    session.flush()
    for question in questions:
        answer = answers.get(question.external_id)
        session.add(
            AnswerSegment(
                tenant_id=actor.tenant_id,
                submission_id=row.id,
                question_id=question.id,
                file_id=file.id,
                text=answer.text if answer else "",
                answer_status=answer.status if answer else AnswerStatus.MISSING,
                source=(source_references or {}).get(question.external_id, {}),
            )
        )
    audit(session, actor, "submission.created", row.id, "Mapped typed answers to approved rubric")
    if source_document is not None:
        source_document.state, source_document.submission_id = "CONFIRMED", row.id
        audit(
            session,
            actor,
            "document.machine_mapped" if automatic_mapping else "document.mapping_confirmed",
            source_document.id,
            "AI mapped source answers; no human transcription approval was recorded"
            if automatic_mapping
            else "Human confirmed every question and reviewed every original page",
            submission_id=str(row.id),
            confirmation_hash=source_document.confirmation_hash,
        )
    session.commit()
    return submission_view(row)


def latest_decisions(session, submission):
    rows = session.scalars(
        select(Decision)
        .where(
            Decision.tenant_id == submission.tenant_id,
            Decision.submission_id == submission.id,
        )
        .order_by(Decision.version.desc())
    )
    latest = {}
    for row in rows:
        latest.setdefault(row.question_id, row)
    return latest


def run_view(session, run):
    if run.execution_mode == "background":
        from backend.app.services.grading_queue import run_view as queued_view

        return queued_view(session, run)
    ids = list(
        session.scalars(
            select(RunSubmission.submission_id).where(
                RunSubmission.tenant_id == run.tenant_id,
                RunSubmission.run_id == run.id,
            )
        )
    )
    costs = (
        budget.totals(session, run.tenant_id, run.id)
        if run.provider == "openai"
        else {
            "actual_cost_usd": "0.00",
            "reserved_cost_usd": "0.00",
            "unreconciled_calls": 0,
            "provider_call_count": 0,
            "cost_basis": "offline",
        }
    )
    return {
        "id": str(run.id),
        "status": run.status,
        "submission_ids": [str(i) for i in ids],
        "rubric_version_id": str(run.rubric_version_id),
        "mode": "visual_background"
        if run.execution_mode == "visual_background"
        else "synchronous_openai"
        if run.provider == "openai"
        else "synchronous_offline",
        "grading_strategy": run.grading_strategy,
        **costs,
        "provider": run.provider,
        "simulated": run.provider == "fake",
        "error_code": run.error_code,
    }


def create_run(session: Session, actor: Actor, assignment_id: UUID, data: RunCreate):
    if data.model_profile == "coding-economy":
        assignment_access(session, actor, assignment_id, write=True, instructor=True)
    if data.execution_mode == "visual_background":
        from backend.app.services.visual_regrading import enqueue

        return enqueue(session, actor, assignment_id, data)
    if data.execution_mode == "background":
        from backend.app.services.grading_queue import create_run as enqueue

        return enqueue(session, actor, assignment_id, data)
    assignment = assignment_access(session, actor, assignment_id, write=True)
    payload = data.compatible_payload()
    payload.pop("execution_mode")  # Preserve historical synchronous request hashes.
    if data.provider == "fake" and not data.allow_live and not data.content_authorized:
        for field in ("provider", "allow_live", "content_authorized"):
            payload.pop(field)  # Preserve hashes for pre-integration offline runs.
    request_hash = digest(payload)
    existing = session.scalar(
        select(Run).where(
            Run.tenant_id == actor.tenant_id,
            Run.assignment_id == assignment.id,
            Run.idempotency_key == data.idempotency_key,
        )
    )
    if existing:
        if existing.request_hash != request_hash:
            raise WorkflowError(409, "Idempotency key was used with different input")
        return run_view(session, existing)
    if data.provider == "openai":
        settings = get_settings()
        if not settings.live_api_enabled or settings.llm_provider != "openai":
            raise WorkflowError(403, "Live OpenAI grading is disabled")
        if not data.allow_live or not data.content_authorized:
            raise WorkflowError(422, "Confirm paid API use and authorization to send this material")
        assignment_access(session, actor, assignment_id, instructor=True)
    rubric_row = rubric_access(session, actor, data.rubric_version_id)
    if rubric_row.assignment_id != assignment.id or rubric_row.state != "APPROVED":
        raise WorkflowError(409, "Run requires this assignment's approved rubric")
    from backend.app.services.visual_regrading import validate_scope

    validate_scope(rubric_row, data)
    if data.model_profile == "coding-economy":
        assignment_access(session, actor, assignment_id, write=True, instructor=True)
    if data.grading_model:
        from backend.app.providers.pricing import load_price, load_vision_price

        try:
            (
                load_vision_price
                if data.grading_strategy in {"direct_visual", "ocr_assisted_visual"}
                else load_price
            )(data.grading_model)
        except ValueError as exc:
            raise WorkflowError(422, "Choose a model with verified pricing") from exc
    if len(set(data.submission_ids)) != len(data.submission_ids):
        raise WorkflowError(422, "Duplicate submission IDs")
    if data.spend_cap_usd > min(assignment.budget_limit_usd, get_settings().run_budget_usd):
        raise WorkflowError(422, "Run cap exceeds configured budget")
    submissions = [
        submission_access(session, actor, i, write=True)
        for i in sorted(data.submission_ids, key=str)
    ]
    for submission in submissions:
        if (
            submission.assignment_id != assignment.id
            or submission.rubric_version_id != rubric_row.id
            or submission.status
            not in (
                {"READY", "FAILED", "REVIEW_REQUIRED", "READY_FOR_APPROVAL"}
                if data.question_ids
                else {"READY", "FAILED"}
            )
        ):
            raise WorkflowError(
                409, "Submission must be ready/failed and pinned to the selected rubric"
            )
    from backend.app.services.grading_queue import ensure_new_run_allowed

    for submission in submissions:
        ensure_new_run_allowed(session, actor, submission)
    if data.provider == "openai" and data.grading_strategy == "text_only":
        for submission in submissions:
            segments = session.scalars(
                select(AnswerSegment).where(
                    AnswerSegment.tenant_id == actor.tenant_id,
                    AnswerSegment.submission_id == submission.id,
                )
            ).all()
            if data.model_profile == "coding-economy" and any(
                s.source.get("kind") != "code" or s.source.get("flags") for s in segments
            ):
                raise WorkflowError(422, "Use source-bound coding uploads for code grading")
            if not any(
                (s.answer_status == "answered" and s.text.strip()) or s.answer_status == "blank"
                for s in segments
            ) and not (
                segments and all(s.source.get("mapping_mode") == "automatic" for s in segments)
            ):
                raise WorkflowError(
                    409,
                    "No readable answers are included. "
                    "Prepare and save the answer text before AI grading",
                )
    run = Run(
        tenant_id=actor.tenant_id,
        assignment_id=assignment.id,
        rubric_version_id=rubric_row.id,
        idempotency_key=data.idempotency_key,
        request_hash=request_hash,
        spend_cap_usd=data.spend_cap_usd,
        status="GRADING",
        provider=data.provider,
        grading_strategy=data.grading_strategy,
        options={
            "model_profile": model_profile(
                data.model_profile, data.grading_strategy, data.routing_policy
            ),
            **(
                {"coding_tests": [t.model_dump(mode="json") for t in data.coding_tests]}
                if data.coding_tests
                else {}
            ),
            **(
                {"coding_runner_image": get_settings().coding_runner_image}
                if data.model_profile == "coding-economy"
                else {}
            ),
            "grading_style": data.grading_style,
            "routing_policy": data.routing_policy,
            "grading_model": data.grading_model
            or (
                get_settings().visual_grading_model
                if data.grading_strategy in {"direct_visual", "ocr_assisted_visual"}
                else get_settings().openai_model
            )
            if data.provider == "openai"
            else data.grading_model,
            "verification_model": get_settings().visual_verification_model,
            "final_model": None
            if model_profile(data.model_profile, data.grading_strategy, data.routing_policy)
            in {"typed-economy", "coding-economy"}
            else get_settings().visual_final_model,
            "image_scope": data.image_scope,
            "max_visual_attempts": data.max_visual_attempts,
            "question_ids": data.question_ids,
            "criterion_ids": data.criterion_ids,
            "force_reprocess": data.force_reprocess,
        },
    )
    session.add(run)
    session.flush()
    for submission in submissions:
        submission.status = "GRADING"
        session.add(
            RunSubmission(tenant_id=actor.tenant_id, run_id=run.id, submission_id=submission.id)
        )
    audit(
        session,
        actor,
        "run.started",
        run.id,
        "Synchronous grading",
        provider=data.provider,
        allow_live=data.allow_live,
        content_authorized=data.content_authorized,
    )
    session.commit()  # Durable job identity/status before any grading work.
    run_id = run.id
    visual = data.provider == "openai" and data.grading_strategy in {
        "direct_visual",
        "ocr_assisted_visual",
    }
    try:
        prepared = {}
        if data.provider == "openai":
            # Do not hold score-write transactions during provider requests. Visual
            # questions checkpoint independently; the ledger remains durable on failure.
            for submission in submissions:

                def checkpoint(question_id, proposal, paper=submission):
                    grade_submission(
                        session,
                        actor,
                        run,
                        paper,
                        rubric_row,
                        prepared={question_id: proposal},
                        question_scope={question_id},
                    )
                    paper.status = "GRADING"
                    session.commit()

                prepared[submission.id] = grade_submission(
                    session,
                    actor,
                    run,
                    submission,
                    rubric_row,
                    prepare_only=True,
                    on_prepared=checkpoint if visual else None,
                )
        for submission in submissions:
            if visual:
                update_grading_status(session, submission, len(rubric_row.content["questions"]))
            elif data.provider == "openai":
                grade_submission(
                    session, actor, run, submission, rubric_row, prepared=prepared[submission.id]
                )
            else:
                grade_submission(session, actor, run, submission, rubric_row)
        run.status = "COMPLETED"
        audit(
            session,
            actor,
            "run.completed",
            run.id,
            "Grading proposals recorded",
            provider=data.provider,
        )
        session.commit()
    except Exception as exc:
        session.rollback()
        run = scoped(session, actor, Run, run_id)
        run.status, run.error_code = (
            "FAILED",
            ("GRADING_ERROR" if data.provider == "openai" else "OFFLINE_GRADING_ERROR"),
        )
        for identifier in data.submission_ids:
            scoped(session, actor, Submission, identifier).status = "FAILED"
        audit(
            session,
            actor,
            "run.failed",
            run.id,
            "Grading stopped; saved proposals are retained. Charges remain in the ledger.",
            failure_type=type(exc).__name__,
        )
        session.commit()
        raise WorkflowError(500, "Run failed; inspect its recorded status") from exc
    return run_view(session, run)


def grade_submission(
    session,
    actor,
    run,
    submission,
    rubric_row,
    *,
    prepared=None,
    prepare_only=False,
    question_scope=None,
    on_prepared=None,
):
    rubric = Rubric.model_validate(rubric_row.content)
    by_id = {q.id: q for q in rubric.questions}
    segments = list(
        session.scalars(
            select(AnswerSegment).where(
                AnswerSegment.tenant_id == actor.tenant_id,
                AnswerSegment.submission_id == submission.id,
            )
        )
    )
    file = scoped(session, actor, File, submission.file_id)
    document = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.submission_id == submission.id,
        )
    )
    if file.mime != "application/json" or document is not None:
        if document is None or document.state != "CONFIRMED":
            raise WorkflowError(409, "Document mapping must be confirmed before grading")
        from backend.app.services.documents import original_bytes

        original_bytes(session, actor, document)
    context = {}
    for item in segments:
        item_question = scoped(session, actor, Question, item.question_id)
        item_refs = [
            Evidence(file_id=str(file.id), sha256=file.sha256, **ref)
            for ref in (item.source or {}).get("references", [])
        ]
        context[item_question.external_id] = AnswerContext(
            text=item.text,
            status=item.answer_status,
            evidence=item_refs
            or [Evidence(file_id=str(file.id), sha256=file.sha256, page=1, excerpt=item.text)],
            flags=(item.source or {}).get("flags", []),
        )
    needs_review = False
    proposals = {}
    grading_settings = get_settings().model_copy(
        update={
            "typed_economy_mode": (run.options or {}).get("model_profile")
            in {"typed-economy", "coding-economy"},
            "coding_runner_image": (run.options or {}).get(
                "coding_runner_image", get_settings().coding_runner_image
            ),
            "grading_style": (run.options or {}).get("grading_style", "normal"),
            "grading_routing_policy": (run.options or {}).get("routing_policy", "legacy"),
            "openai_model": (run.options or {}).get("grading_model") or get_settings().openai_model,
            "visual_verification_model": (run.options or {}).get(
                "verification_model", get_settings().visual_verification_model
            ),
            "visual_final_model": (run.options or {}).get(
                "final_model", get_settings().visual_final_model
            ),
            "visual_max_attempts": min(
                get_settings().visual_max_attempts,
                (run.options or {}).get("max_visual_attempts", 3),
            ),
        }
    )
    ordered_ids = []

    def visit(identifier):
        if identifier in ordered_ids:
            return
        for dependency in by_id[identifier].depends_on:
            visit(dependency)
        ordered_ids.append(identifier)

    for identifier in by_id:
        visit(identifier)
    segments.sort(
        key=lambda segment: ordered_ids.index(
            scoped(session, actor, Question, segment.question_id).external_id
        )
    )
    for segment in segments:
        question_row = scoped(session, actor, Question, segment.question_id)
        question = by_id[question_row.external_id]
        if (run.options or {}).get("routing_policy") in {"selective-v1", "selective-v2"}:
            from backend.app.services.grading_policy import effective_question

            question = effective_question(
                question,
                imported=bool(rubric.source and not rubric.source.reviewed),
                style=grading_settings.grading_style,
            )
        if (run.options or {}).get("routing_policy") == "selective-v2":
            from backend.app.services.grading_policy import half_mark_question

            question = half_mark_question(question)
        if question_scope is not None and question_row.id not in question_scope:
            continue
        if (run.options or {}).get("question_ids") and question.id not in run.options[
            "question_ids"
        ]:
            continue
        answer = TypedAnswer(
            question_id=question.id, status=segment.answer_status, text=segment.text
        )
        refs = [
            Evidence(file_id=str(file.id), sha256=file.sha256, **ref)
            for ref in (segment.source or {}).get("references", [])
        ]
        evidence = (
            refs[0]
            if refs
            else Evidence(file_id=str(file.id), sha256=file.sha256, page=1, excerpt=segment.text)
        )
        call_id = None
        provider = "deterministic" if question.type in {"mcq", "numeric"} else "fake"
        model = "local-rules-v1" if provider == "deterministic" else "synthetic-fixture-v1"
        tier, prompt_version = (0 if provider == "deterministic" else 1), "offline-v1"
        if prepared is not None:
            result, provider, model, tier, prompt_version, call_id = prepared[question_row.id]
        elif (run.options or {}).get("model_profile") == "coding-economy":
            from backend.app.graders.coding import grade as grade_code

            result, provider, model, tier, prompt_version, call_id = grade_code(
                engine=session.get_bind().engine,
                actor=actor,
                run=run,
                question=question,
                answer=answer,
                evidence=evidence,
                refs=refs,
                settings=grading_settings,
            )
        elif run.provider == "openai" and run.grading_strategy in {
            "direct_visual",
            "ocr_assisted_visual",
        }:
            from backend.app.services.visual_grading import grade

            result, provider, model, tier, prompt_version, call_id = grade(
                session, actor, run, submission, segment, question, file, context
            )
        elif run.grading_strategy == "deterministic":
            result = (
                verify_math(question, answer, context)
                if any(c.math_check for c in question.criteria)
                else DeterministicGrader().grade(question, answer, evidence)
            )
        elif any(c.math_check for c in question.criteria):
            result = verify_math(question, answer, context)
            provider, model, tier, prompt_version = "math-verifier", MATH_VERSION, 0, MATH_VERSION
            uncovered = any(c.math_check is None for c in question.criteria)
            source_clear = not any(
                flag != "TRANSCRIPTION_GRADE_REVIEW_REQUIRED"
                for flag in (segment.source or {}).get("flags", [])
            )
            if (
                uncovered
                and run.provider == "openai"
                and answer.status == AnswerStatus.ANSWERED
                and not question.depends_on
                and source_clear
                and question.prompt.strip()
                and (question.type != "math" or (question.reference_answer or "").strip())
            ):
                grader = CascadedTextGrader(
                    engine=session.get_bind().engine,
                    tenant_id=actor.tenant_id,
                    run_id=run.id,
                    run_cap=run.spend_cap_usd,
                    settings=grading_settings,
                    sources=refs,
                )
                proposed = grader.grade(question, answer, evidence)
                call_id = grader.call_id
                if call_id:
                    result = cross_check(proposed, result, question)
                    provider, model, tier = (
                        "openai+math",
                        grader.model
                        if grader.model != "not-called"
                        else get_settings().openai_model,
                        2,
                    )
                    prompt_version = f"{PROMPT_VERSION}+{MATH_VERSION}"
        elif run.provider == "openai":
            local = DeterministicGrader().grade(question, answer, evidence)
            if answer.status != AnswerStatus.ANSWERED:
                result, provider, model, tier = local, "deterministic", "local-rules-v1", 0
            elif question.type in {"mcq", "numeric"} and not any(
                c.points is None for c in local.criteria
            ):
                result, provider, model, tier = local, "deterministic", "local-rules-v1", 0
            elif question.depends_on or any(
                flag != "TRANSCRIPTION_GRADE_REVIEW_REQUIRED"
                for flag in (segment.source or {}).get("flags", [])
            ):
                result = unresolved(
                    question,
                    answer,
                    "DEPENDENCY_REVIEW_REQUIRED"
                    if question.depends_on
                    else "SOURCE_MAPPING_REVIEW_REQUIRED",
                )
                provider, model, tier = "local-review", "review-rules-v1", 0
            else:
                grader = CascadedTextGrader(
                    engine=session.get_bind().engine,
                    tenant_id=actor.tenant_id,
                    run_id=run.id,
                    run_cap=run.spend_cap_usd,
                    settings=grading_settings,
                    sources=refs,
                )
                result = grader.grade(question, answer, evidence)
                call_id = grader.call_id
                provider = "openai" if call_id else "local-review"
                model = (
                    (grader.model if grader.model != "not-called" else get_settings().openai_model)
                    if call_id
                    else "review-rules-v1"
                )
                tier, prompt_version = (2 if call_id else 0), PROMPT_VERSION
        else:
            grader = (
                DeterministicGrader() if question.type in {"mcq", "numeric"} else FakeTextGrader()
            )
            result = grader.grade(question, answer, evidence)
        if (
            refs
            and result.grading_strategy not in {"direct_visual", "ocr_assisted_visual"}
            and provider not in {"openai", "openai+math", "math-verifier", "openai-visual"}
        ):
            for score in result.criteria:
                if score.evidence:
                    score.evidence = refs
        if result.grading_strategy not in {"direct_visual", "ocr_assisted_visual"}:
            result.flags = list(
                dict.fromkeys([*result.flags, *(segment.source or {}).get("flags", [])])
            )
        result.validate_against(question, {str(file.id): file.sha256})
        if prepare_only:
            if result.grading_strategy in {"direct_visual", "ocr_assisted_visual"}:
                from backend.app.services.visual_grading import context_from_result

                context[question.id] = context_from_result(question, result, context[question.id])
            proposals[question_row.id] = (result, provider, model, tier, prompt_version, call_id)
            if on_prepared:
                on_prepared(question_row.id, proposals[question_row.id])
            continue
        attempt = Attempt(
            tenant_id=actor.tenant_id,
            run_id=run.id,
            submission_id=submission.id,
            question_id=question_row.id,
            attempt_no=1,
            provider=provider,
            model=model,
            tier=tier,
            prompt_version=prompt_version,
            provider_call_id=call_id,
            input_hash=digest(
                {
                    **(
                        {
                            "coding": {
                                k: result.coding_provenance.get(k)
                                for k in ["test_spec_sha256", "runner", "image"]
                            }
                        }
                        if result.coding_provenance
                        else {}
                    ),
                    "rubric": rubric_row.content_hash,
                    "answer": answer.model_dump(mode="json"),
                    **(
                        {
                            "dependency_inputs": {
                                identifier: {
                                    "status": context[identifier].status,
                                    "text": context[identifier].text,
                                    "flags": context[identifier].flags,
                                }
                                for identifier in question.depends_on
                                if identifier in context
                            }
                        }
                        if any(c.math_check for c in question.criteria)
                        else {}
                    ),
                }
            ),
            result=result.model_dump(mode="json"),
        )
        session.add(attempt)
        session.flush()
        criteria = {
            c.external_id: c
            for c in session.scalars(
                select(Criterion).where(
                    Criterion.tenant_id == actor.tenant_id,
                    Criterion.question_id == question_row.id,
                )
            )
        }
        for score in result.criteria:
            session.add(
                CriterionScore(
                    tenant_id=actor.tenant_id,
                    attempt_id=attempt.id,
                    criterion_id=criteria[score.id].id,
                    points=score.points,
                    evidence=[e.model_dump(mode="json") for e in score.evidence],
                    reason=score.reason,
                )
            )
        has_unresolved = any(c.points is None for c in result.criteria)
        # Automatic mode asks for intervention only on actual exceptions. The generic
        # AI-origin label remains in immutable results, but final approval covers it.
        informational = {"SIMULATED"}
        if (segment.source or {}).get("mapping_mode") == "automatic":
            informational.add("AI_PROPOSAL_REVIEW")
        flagged = any(flag not in informational for flag in result.flags)
        review_required = (
            has_unresolved
            or flagged
            or any(c.assessment and c.assessment.requires_review for c in result.criteria)
        )
        needs_review |= review_required
        previous_decision = latest_decisions(session, submission).get(question_row.id)
        if previous_decision:
            for old_review in session.scalars(
                select(Review).where(
                    Review.tenant_id == actor.tenant_id,
                    Review.decision_id == previous_decision.id,
                    Review.status == "OPEN",
                )
            ):
                old_review.status = "SUPERSEDED"
        decision = Decision(
            tenant_id=actor.tenant_id,
            submission_id=submission.id,
            question_id=question_row.id,
            chosen_attempt_id=attempt.id,
            points=None if has_unresolved else sum((c.points for c in result.criteria), Decimal(0)),
            state="NEEDS_REVIEW" if review_required else "VALIDATED",
            reason="; ".join(result.flags) if review_required else "Validated proposal",
            criterion_scores=[c.model_dump(mode="json") for c in result.criteria],
            version=previous_decision.version + 1 if previous_decision else 1,
        )
        session.add(decision)
        session.flush()
        if review_required:
            session.add(
                Review(
                    tenant_id=actor.tenant_id,
                    decision_id=decision.id,
                    reason=decision.reason or "UNRESOLVED_CRITERION",
                )
            )
    if prepare_only:
        return proposals
    update_grading_status(session, submission, len(rubric.questions))


def update_grading_status(session, submission, question_count):
    current = latest_decisions(session, submission)
    all_resolved = len(current) == question_count and all(
        d.points is not None and d.state in {"VALIDATED", "HUMAN_RESOLVED"}
        for d in current.values()
    )
    submission.status = "READY_FOR_APPROVAL" if all_resolved else "REVIEW_REQUIRED"
    session.flush()


def grades_view(session, actor, submission_id):
    submission = submission_access(session, actor, submission_id)
    decisions = latest_decisions(session, submission)
    questions = list(
        session.scalars(
            select(Question)
            .where(
                Question.tenant_id == actor.tenant_id,
                Question.rubric_version_id == submission.rubric_version_id,
            )
            .order_by(Question.external_id)
        )
    )
    output = []
    resolved_points = Decimal(0)
    unresolved_maximum = Decimal(0)
    resolved_maximum = Decimal(0)
    complete = len(decisions) == len(questions) and bool(questions)
    for question in questions:
        decision = decisions.get(question.id)
        segment = session.scalar(
            select(AnswerSegment).where(
                AnswerSegment.tenant_id == actor.tenant_id,
                AnswerSegment.submission_id == submission.id,
                AnswerSegment.question_id == question.id,
            )
        )
        history = list(
            session.scalars(
                select(Attempt)
                .where(
                    Attempt.tenant_id == actor.tenant_id,
                    Attempt.submission_id == submission.id,
                    Attempt.question_id == question.id,
                )
                .order_by(Attempt.created_at)
            )
        )
        review = (
            session.scalar(
                select(Review).where(
                    Review.tenant_id == actor.tenant_id,
                    Review.decision_id == decision.id,
                    Review.status == "OPEN",
                )
            )
            if decision
            else None
        )
        complete &= decision is not None and decision.points is not None
        details = []
        by_criterion = {c["id"]: c for c in decision.criterion_scores} if decision else {}
        rules = {c["id"]: c for c in question.rules["criteria"]}
        q_resolved = Decimal(0)
        q_unresolved = Decimal(0)
        for cid, rule in rules.items():
            from backend.app.domain.grading import criterion_status

            score = by_criterion.get(
                cid, {"id": cid, "points": None, "reason": "Not yet evaluated", "evidence": []}
            )
            maximum = Decimal(rule["max_points"])
            if score["points"] is None:
                q_unresolved += maximum
            else:
                q_resolved += Decimal(score["points"])
                resolved_maximum += maximum
            details.append(
                {
                    **score,
                    "maximum_marks": str(maximum),
                    "description": rule["description"],
                    "evaluation_status": criterion_status(score),
                }
            )
        resolved_points += q_resolved
        unresolved_maximum += q_unresolved
        latest_result = next(
            (
                a.result
                for a in reversed(history)
                if decision and a.id == decision.chosen_attempt_id
            ),
            {},
        )
        chosen = next((a for a in history if decision and a.id == decision.chosen_attempt_id), None)
        chosen_run = session.get(Run, chosen.run_id) if chosen else None
        output.append(
            {
                "routing_policy": (chosen_run.options or {}).get("routing_policy", "legacy")
                if chosen_run
                else "legacy",
                "question_id": question.external_id,
                "max_points": str(question.max_points),
                "answer_text": segment.text if segment else "",
                "answer_status": segment.answer_status if segment else "missing",
                "source": segment.source if segment else {},
                "state": "NEEDS_REVIEW" if review else decision.state if decision else "PENDING",
                "points": str(decision.points)
                if decision and decision.points is not None
                else None,
                "criteria": details if decision else [],
                "resolved_points": str(q_resolved),
                "unresolved_maximum": str(q_unresolved),
                "coding": latest_result.get("coding_provenance"),
                "grading_strategy": latest_result.get("grading_strategy", "text_only"),
                "approved_context": question.rules,
                "review": {
                    "id": str(review.id),
                    "revision": review.revision,
                    "reason": review.reason,
                }
                if review
                else None,
                "attempts": [
                    {"id": str(a.id), "provider": a.provider, "model": a.model, "result": a.result}
                    for a in history
                ],
            }
        )
    total = sum((d.points for d in decisions.values()), Decimal(0)) if complete else None
    run_id = session.scalar(
        select(RunSubmission.run_id)
        .where(
            RunSubmission.tenant_id == actor.tenant_id,
            RunSubmission.submission_id == submission.id,
        )
        .order_by(RunSubmission.created_at.desc())
    )
    from backend.app.services import answer_revisions
    from backend.app.services.cost_reports import paper_totals

    return {
        **submission_view(submission, session),
        "assignment_id": str(submission.assignment_id),
        "visual_grading_enabled": get_settings().live_api_enabled
        and get_settings().vision_transcription_enabled,
        "questions": output,
        "run_id": str(run_id) if run_id else None,
        "total": str(total) if total is not None else None,
        "provisional_points": str(resolved_points),
        "resolved_maximum": str(resolved_maximum),
        "unresolved_maximum": str(unresolved_maximum),
        "max_points": str(sum((q.max_points for q in questions), Decimal(0))),
        "simulated": not any(
            (a["provider"].startswith("openai") or a["provider"] == "python-tests")
            for q in output
            for a in q["attempts"]
        ),
        "grading_readiness": answer_revisions.readiness(session, actor, submission),
        "grading_style": (session.get(Run, run_id).options or {}).get("grading_style", "normal")
        if run_id
        else "normal",
        "routing_policy": (session.get(Run, run_id).options or {}).get("routing_policy", "legacy")
        if run_id
        else "legacy",
        "cost": paper_totals(session, actor.tenant_id, submission.id),
    }


def resolve_review(session, actor, review_id, data: ReviewResolve):
    review = scoped(session, actor, Review, review_id, lock=True)
    old = scoped(session, actor, Decision, review.decision_id)
    submission = submission_access(session, actor, old.submission_id, write=True)
    check_revision(review.revision, data.expected_revision)
    if review.status != "OPEN" or submission.status != "REVIEW_REQUIRED":
        raise WorkflowError(409, "Review is closed or submission is locked")
    if latest_decisions(session, submission).get(old.question_id).id != old.id:
        raise WorkflowError(409, "Review does not reference the current decision")
    question_row = scoped(session, actor, Question, old.question_id)
    from backend.app.domain.rubric import Question as QuestionContract

    question = QuestionContract.model_validate(question_row.rules)
    attempt = session.get(Attempt, old.chosen_attempt_id) if old.chosen_attempt_id else None
    grading_run = session.get(Run, attempt.run_id) if attempt else None
    if grading_run and (grading_run.options or {}).get("routing_policy") == "selective-v2":
        from backend.app.services.grading_policy import half_mark_question

        question = half_mark_question(question)
    scores = {score.id: score.points for score in data.criteria}
    if len(scores) != len(data.criteria) or set(scores) != {c.id for c in question.criteria}:
        raise WorkflowError(422, "All exact criterion IDs are required")
    for criterion in question.criteria:
        validate_points(scores[criterion.id], criterion, AnswerStatus.ANSWERED)
    source = {c["id"]: c for c in old.criterion_scores}
    decided = [
        source[c.id]
        if source[c.id].get("assessment")
        and not source[c.id]["assessment"]["requires_review"]
        and source[c.id]["points"] is not None
        and Decimal(source[c.id]["points"]) == scores[c.id]
        else {
            **source[c.id],
            "points": str(scores[c.id]),
            "reason": data.reason,
            **(
                {
                    "assessment": {
                        **source[c.id]["assessment"],
                        "manual_override": True,
                        "grading": "resolved",
                        "requires_review": False,
                    }
                }
                if source[c.id].get("assessment")
                else {}
            ),
        }
        for c in question.criteria
    ]
    decision = Decision(
        tenant_id=actor.tenant_id,
        submission_id=submission.id,
        question_id=old.question_id,
        chosen_attempt_id=old.chosen_attempt_id,
        points=sum(scores.values(), Decimal(0)),
        state="HUMAN_RESOLVED",
        reviewer_id=actor.user_id,
        reason=data.reason,
        version=old.version + 1,
        criterion_scores=decided,
    )
    session.add(decision)
    review.status, review.resolved_by, review.resolved_at = (
        "RESOLVED",
        actor.user_id,
        datetime.now(UTC),
    )
    session.flush()
    latest = latest_decisions(session, submission)
    remaining = session.scalar(
        select(func.count())
        .select_from(Review)
        .join(
            Decision,
            (Decision.id == Review.decision_id) & (Decision.tenant_id == Review.tenant_id),
        )
        .where(
            Decision.submission_id == submission.id,
            Review.tenant_id == actor.tenant_id,
            Review.status == "OPEN",
        )
    )
    if not remaining and all(
        d.points is not None and d.state in {"VALIDATED", "HUMAN_RESOLVED"} for d in latest.values()
    ):
        submission.status = "READY_FOR_APPROVAL"
    audit(
        session,
        actor,
        "review.resolved",
        review.id,
        data.reason,
        previous_decision=str(old.id),
        new_decision=str(decision.id),
    )
    session.commit()
    return grades_view(session, actor, submission.id)


def open_review(session, actor, submission_id, external_id, expected_revision, reason):
    submission = submission_access(session, actor, submission_id, write=True)
    check_revision(submission.lock_version, expected_revision)
    if submission.status not in {"REVIEW_REQUIRED", "READY_FOR_APPROVAL"}:
        raise WorkflowError(409, "Only proposed grades can be reopened for review")
    question = session.scalar(
        select(Question).where(
            Question.tenant_id == actor.tenant_id,
            Question.rubric_version_id == submission.rubric_version_id,
            Question.external_id == external_id,
        )
    )
    if question is None:
        raise WorkflowError(404, "Question not found")
    decision = latest_decisions(session, submission).get(question.id)
    if decision is None:
        raise WorkflowError(409, "Grade this question before reviewing its proposal")
    existing = session.scalar(
        select(Review).where(
            Review.tenant_id == actor.tenant_id,
            Review.decision_id == decision.id,
            Review.status == "OPEN",
        )
    )
    if existing is None:
        session.add(Review(tenant_id=actor.tenant_id, decision_id=decision.id, reason=reason))
        submission.status = "REVIEW_REQUIRED"
        submission.lock_version += 1
        audit(session, actor, "review.opened", decision.id, reason)
        session.commit()
    return grades_view(session, actor, submission.id)


def approve_submission(session, actor, submission_id, expected_revision):
    submission = submission_access(session, actor, submission_id, write=True, instructor=True)
    check_revision(submission.lock_version, expected_revision)
    if submission.status != "READY_FOR_APPROVAL":
        raise WorkflowError(409, "All marks and reviews must be resolved before approval")
    open_reviews = session.scalar(
        select(func.count())
        .select_from(Review)
        .join(
            Decision,
            (Decision.id == Review.decision_id) & (Decision.tenant_id == Review.tenant_id),
        )
        .where(
            Decision.submission_id == submission.id,
            Review.tenant_id == actor.tenant_id,
            Review.status == "OPEN",
        )
    )
    if open_reviews:
        raise WorkflowError(409, "Open reviews prevent approval")
    result = grades_view(session, actor, submission.id)
    if result["total"] is None or any(
        q["state"] not in {"VALIDATED", "HUMAN_RESOLVED"} for q in result["questions"]
    ):
        raise WorkflowError(409, "Unresolved marks prevent approval")
    submission.status, submission.approved_by = "APPROVED", actor.user_id
    submission.approved_at = datetime.now(UTC)
    audit(
        session,
        actor,
        "submission.approved",
        submission.id,
        "Instructor approved final marks",
        total=result["total"],
    )
    session.commit()
    return grades_view(session, actor, submission.id)


def safe_cell(text: str) -> str:
    unsafe = text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n"))
    return "'" + text if unsafe else text


def csv_content(snapshot: list) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["pseudonym", "submission_id", "total", "max_points", "status"])
    for row in snapshot:
        writer.writerow(
            [safe_cell(row["pseudonym"]), row["id"], row["total"], row["max_points"], "APPROVED"]
        )
    return output.getvalue()


def approved_assignment_csv(session, actor, assignment_id):
    """Download saved, approved marks across runs without releasing any new grades."""
    from backend.app.services import paper_archives

    assignment_access(session, actor, assignment_id, instructor=True)
    submissions = session.scalars(
        select(Submission)
        .where(
            Submission.tenant_id == actor.tenant_id,
            Submission.assignment_id == assignment_id,
            Submission.status.in_(["APPROVED", "EXPORTED"]),
            ~Submission.id.in_(paper_archives.submission_ids(actor.tenant_id)),
        )
        .order_by(Submission.approved_at, Submission.created_at, Submission.id)
    ).all()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Paper name", "Marks"])
    for submission in submissions:
        result = grades_view(session, actor, submission.id)
        if result["total"] is not None:
            writer.writerow([safe_cell(result["pseudonym"]), result["total"]])
    return output.getvalue()


def export_run(session, actor, run_id, idempotency_key):
    run = run_access(session, actor, run_id, instructor=True)
    if run.status != "COMPLETED":
        raise WorkflowError(409, "Only completed runs can be exported")
    existing = session.scalar(
        select(Export).where(
            Export.tenant_id == actor.tenant_id,
            Export.run_id == run.id,
            Export.idempotency_key == idempotency_key,
        )
    )
    if existing:
        return csv_content(existing.snapshot)
    identifiers = list(
        session.scalars(
            select(RunSubmission.submission_id)
            .where(
                RunSubmission.tenant_id == actor.tenant_id,
                RunSubmission.run_id == run.id,
            )
            .order_by(RunSubmission.submission_id)
        )
    )
    snapshot = []
    for identifier in identifiers:
        submission = submission_access(session, actor, identifier, write=True, instructor=True)
        if submission.status not in {"APPROVED", "EXPORTED"}:
            raise WorkflowError(409, "Approve every submission in this run before export")
        result = grades_view(session, actor, identifier)
        if result["total"] is None:
            raise WorkflowError(409, "Unresolved marks prevent export")
        snapshot.append({key: result[key] for key in ["pseudonym", "id", "total", "max_points"]})
    content = csv_content(snapshot)
    record = Export(
        tenant_id=actor.tenant_id,
        run_id=run.id,
        approved_by=actor.user_id,
        idempotency_key=idempotency_key,
        snapshot=snapshot,
        content_hash=hashlib.sha256(content.encode()).hexdigest(),
    )
    session.add(record)
    session.flush()
    for identifier in identifiers:
        scoped(session, actor, Submission, identifier).status = "EXPORTED"
    audit(
        session,
        actor,
        "run.exported",
        record.id,
        "Exported approved marks",
        hash=record.content_hash,
        run_id=str(run.id),
    )
    session.commit()
    return content
