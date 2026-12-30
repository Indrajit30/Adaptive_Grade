"""Durable targeted regrading and immutable source corrections; no historical rewrites."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.domain.requests import RunCreate
from backend.app.models import (
    AutomaticExam,
    DocumentUpload,
    Run,
    RunSubmission,
    SourceCorrection,
)
from backend.app.services import documents
from backend.app.services import workflow as flow
from backend.app.services.grading_policy import model_profile


def validate_scope(rubric, data):
    if data.coding_tests:
        if data.model_profile != "coding-economy":
            raise flow.WorkflowError(422, "Test criteria require the coding profile")
        from backend.app.services.coding_papers import validate_tests

        validate_tests(rubric, data.coding_tests)
    if data.model_profile == "coding-economy" and data.grading_strategy != "text_only":
        raise flow.WorkflowError(422, "Upload coding answers as source text")
    if data.routing_policy == "selective-v2":
        from backend.app.domain.rubric import Question
        from backend.app.services.grading_policy import half_mark_question

        try:
            for value in rubric.content["questions"]:
                half_mark_question(Question.model_validate(value))
        except ValueError as exc:
            raise flow.WorkflowError(422, str(exc)) from exc
    known = {q["id"]: {c["id"] for c in q["criteria"]} for q in rubric.content["questions"]}
    ids = data.question_ids or list(known)
    if not ids or len(set(ids)) != len(ids) or not set(ids) <= set(known):
        raise flow.WorkflowError(422, "Choose exact question IDs from the approved rubric")
    for question, criteria in (data.criterion_ids or {}).items():
        if (
            question not in ids
            or not criteria
            or len(set(criteria)) != len(criteria)
            or not set(criteria) <= known[question]
        ):
            raise flow.WorkflowError(
                422, "Choose exact criteria from the selected approved questions"
            )
    return ids


def affected(rubric, question_id, criterion_ids):
    scope = {question_id: list(criterion_ids)}
    changed = True
    while changed:
        changed = False
        for q in rubric.content["questions"]:
            if q["id"] in scope or not set(q.get("depends_on", [])) & set(scope):
                continue
            explicit = [
                c["id"]
                for c in q["criteria"]
                if c.get("math_check")
                and any(i.get("question_id") in scope for i in c["math_check"].get("inputs", []))
            ]
            scope[q["id"]] = explicit or [c["id"] for c in q["criteria"]]
            changed = True
    return scope


def remaining_paper_cap(session, actor, paper, requested):
    job = session.scalar(
        select(AutomaticExam).where(
            AutomaticExam.tenant_id == actor.tenant_id, AutomaticExam.submission_id == paper.id
        )
    )
    if not job:
        return requested
    from backend.app.services.automatic_exams import cost

    return min(requested, max(Decimal(0), job.spend_cap_usd - sum(cost(session, job))))


def enqueue(session, actor, assignment_id, data):
    assignment = flow.assignment_access(session, actor, assignment_id, write=True, instructor=True)
    settings = flow.get_settings()
    if (
        settings.recovery_read_only
        or not settings.live_api_enabled
        or settings.llm_provider != "openai"
    ):
        raise flow.WorkflowError(409, "Live visual grading is disabled")
    if (
        data.provider != "openai"
        or not data.allow_live
        or not data.content_authorized
        or data.grading_strategy not in {"direct_visual", "ocr_assisted_visual"}
    ):
        raise flow.WorkflowError(
            422, "Authorize a visual grading strategy within the spending limit"
        )
    if len(data.submission_ids) != 1:
        raise flow.WorkflowError(422, "A targeted run grades one paper")
    old = session.scalar(
        select(Run).where(
            Run.tenant_id == actor.tenant_id,
            Run.assignment_id == assignment.id,
            Run.idempotency_key == data.idempotency_key,
        )
    )
    fingerprint = flow.digest(data.compatible_payload())
    if old:
        if old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Regrading key was used with different input")
        return flow.run_view(session, old)
    paper = flow.submission_access(session, actor, data.submission_ids[0], write=True)
    if paper.assignment_id != assignment.id or paper.status in {"GRADING", "APPROVED", "EXPORTED"}:
        raise flow.WorkflowError(409, "This paper is grading or its final result is locked")
    rubric = flow.rubric_access(session, actor, data.rubric_version_id)
    if rubric.id != paper.rubric_version_id or rubric.state != "APPROVED":
        raise flow.WorkflowError(409, "Use this paper's pinned approved marking scheme")
    scope = validate_scope(rubric, data)
    if data.grading_model:
        from backend.app.providers.pricing import load_vision_price

        try:
            load_vision_price(data.grading_model)
        except ValueError as exc:
            raise flow.WorkflowError(422, "Choose a model with verified image pricing") from exc
    cap = remaining_paper_cap(session, actor, paper, data.spend_cap_usd)
    if cap <= 0 or cap > min(assignment.budget_limit_usd, settings.run_budget_usd):
        raise flow.WorkflowError(422, "The paper spending limit has been reached or exceeded")
    # Scope and source observations form part of the immutable input.
    run = Run(
        tenant_id=actor.tenant_id,
        assignment_id=assignment.id,
        rubric_version_id=rubric.id,
        idempotency_key=data.idempotency_key,
        request_hash=fingerprint,
        spend_cap_usd=cap,
        provider="openai",
        execution_mode="visual_background",
        grading_strategy=data.grading_strategy,
        status="QUEUED",
        options={
            "model_profile": model_profile(
                data.model_profile, data.grading_strategy, data.routing_policy
            ),
            **(
                {"coding_tests": [t.model_dump(mode="json") for t in data.coding_tests]}
                if data.coding_tests
                else {}
            ),
            "grading_style": data.grading_style,
            "routing_policy": data.routing_policy,
            "grading_model": data.grading_model or settings.visual_grading_model,
            "verification_model": settings.visual_verification_model,
            "final_model": None
            if model_profile(data.model_profile, data.grading_strategy, data.routing_policy)
            in {"typed-economy", "coding-economy"}
            else settings.visual_final_model,
            "image_scope": data.image_scope,
            "max_visual_attempts": data.max_visual_attempts,
            "question_ids": scope,
            "criterion_ids": data.criterion_ids,
            "force_reprocess": data.force_reprocess,
            "requested_by": str(actor.user_id),
        },
    )
    session.add(run)
    session.flush()
    session.add(RunSubmission(tenant_id=actor.tenant_id, run_id=run.id, submission_id=paper.id))
    paper.status = "GRADING"
    flow.audit(
        session,
        actor,
        "visual_regrade.authorized",
        run.id,
        "Authorized targeted visual grading with retained source history",
        question_ids=scope,
        criterion_ids=data.criterion_ids,
        cap=str(cap),
    )
    session.commit()
    return flow.run_view(session, run)


def correct(session, actor, submission_id, data):
    paper = flow.submission_access(session, actor, submission_id, write=True)
    flow.assignment_access(session, actor, paper.assignment_id, write=True, instructor=True)
    old = session.scalar(
        select(SourceCorrection).where(
            SourceCorrection.tenant_id == actor.tenant_id,
            SourceCorrection.submission_id == paper.id,
            SourceCorrection.idempotency_key == data.idempotency_key,
        )
    )
    fingerprint = flow.digest(data.model_dump(mode="json"))
    if old:
        if old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Correction key was used with different input")
        run = session.scalar(
            select(Run).where(
                Run.tenant_id == actor.tenant_id,
                Run.assignment_id == paper.assignment_id,
                Run.idempotency_key == f"correction:{old.id}",
            )
        )
        return {
            "correction_id": str(old.id),
            "run": flow.run_view(session, run) if run else None,
            "status": "SAVED",
        }
    flow.check_revision(paper.lock_version, data.expected_revision)
    if paper.status in {"GRADING", "APPROVED", "EXPORTED"}:
        raise flow.WorkflowError(409, "This paper is grading or its final result is locked")
    doc = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id, DocumentUpload.submission_id == paper.id
        )
    )
    if doc is None:
        raise flow.WorkflowError(422, "This paper has no image source")
    documents.original_bytes(session, actor, doc)
    rubric = flow.rubric_access(session, actor, paper.rubric_version_id)
    scope = affected(rubric, data.question_id, data.criterion_ids)
    if data.kind == "structure" and data.source_criterion_ids:
        previous_scope = affected(
            rubric, data.source_question_id or data.question_id, data.source_criterion_ids
        )
        for qid, cids in previous_scope.items():
            scope[qid] = list(dict.fromkeys([*scope.get(qid, []), *cids]))
    validate_scope(
        rubric,
        RunCreate(
            rubric_version_id=rubric.id,
            submission_ids=[paper.id],
            idempotency_key="scope",
            question_ids=list(scope),
            criterion_ids=scope,
        ),
    )
    if data.kind == "structure" and any(
        r.page > len(doc.extraction["pages"]) for r in data.regions
    ):
        raise flow.WorkflowError(422, "Correction refers to a page outside this paper")
    item = SourceCorrection(
        tenant_id=actor.tenant_id,
        submission_id=paper.id,
        document_id=doc.id,
        reviewer_id=actor.user_id,
        question_id=data.question_id,
        criterion_ids=data.criterion_ids,
        idempotency_key=data.idempotency_key,
        request_hash=fingerprint,
        reason=data.reason,
        correction={
            "assigned_from": {
                "question_id": data.source_question_id or data.question_id,
                "criterion_ids": data.source_criterion_ids,
            },
            "assigned_to": data.question_id,
            "review_elapsed_ms": data.review_elapsed_ms,
            "kind": data.kind,
            "text": data.text,
            "observed_status": data.observed_status,
            "regions": [r.model_dump(mode="json") for r in data.regions],
        },
    )
    session.add(item)
    session.flush()
    flow.audit(
        session,
        actor,
        "source.corrected",
        item.id,
        data.reason,
        question_id=data.question_id,
        criteria=data.criterion_ids,
    )
    cap = remaining_paper_cap(session, actor, paper, data.spend_cap_usd)
    if cap <= 0 or not data.allow_live or not data.content_authorized:
        session.commit()
        return {
            "correction_id": str(item.id),
            "run": None,
            "status": "SAVED_REGRADING_NOT_AUTHORIZED",
        }
    result = enqueue(
        session,
        actor,
        paper.assignment_id,
        RunCreate(
            execution_mode="visual_background",
            grading_strategy="ocr_assisted_visual",
            question_ids=list(scope),
            criterion_ids=scope,
            rubric_version_id=rubric.id,
            submission_ids=[paper.id],
            idempotency_key=f"correction:{item.id}",
            provider="openai",
            spend_cap_usd=cap,
            allow_live=True,
            content_authorized=True,
            force_reprocess=True,
        ),
    )
    return {"correction_id": str(item.id), "run": result, "status": "REGRADING"}


def process_one(engine, settings):
    if (
        settings.recovery_read_only
        or not settings.live_api_enabled
        or settings.llm_provider != "openai"
    ):
        return False
    with Session(engine) as session:
        now = datetime.now(UTC)
        run = session.scalar(
            select(Run)
            .where(
                Run.execution_mode == "visual_background",
                or_(Run.status == "QUEUED", (Run.status == "GRADING") & (Run.lease_until < now)),
            )
            .order_by(Run.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if not run:
            return False
        actor = Actor(run.tenant_id, UUID(run.options["requested_by"]))
        token = uuid4()
        identifier = run.id
        run.status, run.lease_token = "GRADING", token
        run.lease_until = now + timedelta(
            seconds=max(
                300,
                len(run.options["question_ids"])
                * settings.visual_max_question_calls
                * settings.openai_timeout_seconds
                * 2  # A free full-input count can precede each paid request.
                + 60,
            )
        )
        member = session.scalar(
            select(RunSubmission).where(
                RunSubmission.tenant_id == run.tenant_id, RunSubmission.run_id == run.id
            )
        )
        paper_id = member.submission_id
        session.commit()
        try:
            paper = flow.submission_access(session, actor, paper_id, write=True)
            flow.assignment_access(session, actor, paper.assignment_id, write=True, instructor=True)
            rubric = flow.rubric_access(session, actor, run.rubric_version_id)
            session.commit()
            proposals = flow.grade_submission(session, actor, run, paper, rubric, prepare_only=True)
            session.expire_all()
            if run.status != "GRADING" or run.lease_token != token:
                return True
            flow.grade_submission(session, actor, run, paper, rubric, prepared=proposals)
            run.status = "COMPLETED"
            run.lease_token = run.lease_until = None
            flow.audit(
                session,
                actor,
                "visual_regrade.completed",
                run.id,
                "Targeted criteria updated; unrelated decisions retained",
            )
            session.commit()
        except Exception:
            session.rollback()
            run = session.get(Run, identifier)
            if run.status == "GRADING" and run.lease_token == token:
                run.status, run.error_code = "FAILED", "VISUAL_REGRADING_ERROR"
                run.lease_token = run.lease_until = None
                paper = flow.submission_access(session, actor, paper_id)
                paper.status = (
                    "REVIEW_REQUIRED" if flow.latest_decisions(session, paper) else "FAILED"
                )
                flow.audit(
                    session,
                    actor,
                    "visual_regrade.failed",
                    run.id,
                    "Regrading stopped; prior marks and all charges retained",
                )
                session.commit()
    return True
