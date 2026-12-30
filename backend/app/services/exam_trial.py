"""Bounded full-paper experiment. Never confirms readings or writes marks/decisions."""

from datetime import UTC, datetime
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import func, select

from backend.app.domain.documents import TranscriptionRequestCreate
from backend.app.domain.rubric import Rubric
from backend.app.models import ProviderCall, RubricVersion, Run
from backend.app.providers import trial_grader
from backend.app.services import budget, documents, transcriptions
from backend.app.services import workflow as flow
from backend.app.services.recognition import save_json


def exposure(session, actor):
    session.rollback()
    return Decimal(
        session.scalar(
            select(func.coalesce(func.sum(budget.effective_cost()), 0)).where(
                ProviderCall.tenant_id == actor.tenant_id,
                ProviderCall.billing_month == datetime.now(UTC).strftime("%Y-%m"),
            )
        )
    )


def execute(session, actor, document_id, plan, *, cap, token, directory, settings):
    if not token or len(token) > 120:
        raise flow.WorkflowError(422, "Trial requires a token of 1–120 characters")
    if not settings.live_api_enabled or not settings.vision_transcription_enabled:
        raise flow.WorkflowError(
            409, "Trial requires explicitly enabled paid recognition and grading"
        )
    if max(settings.monthly_budget_usd, settings.run_budget_usd) > cap:
        raise flow.WorkflowError(
            422, "Shared and per-request caps must fit the authorized trial cap"
        )
    document = documents.access(session, actor, document_id, write=True)
    assignment = flow.assignment_access(session, actor, document.assignment_id, instructor=True)
    if document.state != "MAPPING_REQUIRED":
        raise flow.WorkflowError(409, "Use an unconfirmed upload for the diagnostic trial")
    row = flow.scoped(session, actor, RubricVersion, document.rubric_version_id)
    if row.state != "APPROVED":
        raise flow.WorkflowError(409, "Trial requires the pinned, approved rubric")
    rubric = Rubric.model_validate(row.content)
    raw = documents.original_bytes(session, actor, document)
    import hashlib

    if plan.source_sha256 != hashlib.sha256(raw).hexdigest():
        raise flow.WorkflowError(422, "Trial region plan does not match this source")
    pages = {p["number"] for p in document.extraction["pages"]}
    questions = {q.id for q in rubric.questions}
    if (
        set(r.question_id for r in plan.regions) != questions
        or set(r.page for r in plan.regions) != pages
    ):
        raise flow.WorkflowError(422, "Trial plan must cover every question and source page")
    fingerprint = flow.digest(
        {
            "document": str(document.id),
            "plan": plan.model_dump(mode="json"),
            "rubric": str(row.id),
            "cap": str(cap),
            "recognizer": settings.openai_vision_model,
            "grader": settings.openai_model,
        }
    )
    old = session.scalar(
        select(Run).where(
            Run.tenant_id == actor.tenant_id,
            Run.assignment_id == assignment.id,
            Run.idempotency_key == token,
        )
    )
    if old:
        if old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Trial token was used for different inputs")
        raise flow.WorkflowError(
            409, "Trial already started; inspect its saved records before retrying"
        )
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    run = Run(
        tenant_id=actor.tenant_id,
        assignment_id=assignment.id,
        rubric_version_id=row.id,
        idempotency_key=token,
        request_hash=fingerprint,
        spend_cap_usd=cap,
        provider="openai",
        execution_mode="synchronous",
        status="GRADING",
    )
    session.add(run)
    session.flush()
    flow.audit(
        session,
        actor,
        "evaluation.started",
        run.id,
        "Authorized diagnostic trial; no confirmed readings, submissions or grade attempts",
        document_id=str(document.id),
        cap=str(cap),
        rubric_id=str(row.id),
    )
    session.commit()
    report = {
        "trial_id": str(run.id),
        "document_id": str(document.id),
        "source_sha256": plan.source_sha256,
        "rubric_id": str(row.id),
        "authorized_cap_usd": str(cap),
        "human_verified": False,
        "official_grade": False,
        "readings": [],
        "grades": [],
        "limitations": [
            "Unverified OCR; diagnostic LLM baseline only",
            "No independent mathematical verification in this trial",
            "Blank question-text fields use unchanged approved reference context",
        ],
    }
    for index, region in enumerate(plan.regions, start=1):
        remaining = (cap - exposure(session, actor)).quantize(
            Decimal("0.000001"), rounding=ROUND_DOWN
        )
        if remaining <= 0:
            report["stopped_reason"] = "SHARED_BUDGET_LIMIT"
            break
        data = TranscriptionRequestCreate(
            question_id=region.question_id,
            page=region.page,
            bbox=region.bbox,
            idempotency_key=f"trial:{run.id.hex}:{region.id}",
            spend_cap_usd=min(Decimal("0.15"), remaining),
            allow_live=True,
            content_authorized=True,
        )
        result = transcriptions.create_request(session, actor, document.id, data)
        reading = {"region": region.model_dump(mode="json"), "request": result}
        report["readings"].append(reading)
        save_json(directory / f"reading-{index:03}.json", reading)
    for index, question in enumerate(rubric.questions, start=1):
        sources = []
        incomplete = False
        for reading in report["readings"]:
            if reading["region"]["question_id"] != question.id:
                continue
            proposal = reading["request"].get("proposal")
            if reading["request"]["status"] != "COMPLETED" or not proposal:
                incomplete = True
                continue
            sources.append(
                {
                    "source_id": f"s{len(sources)}",
                    "text": proposal["text"] or "",
                    "extraction_status": proposal["status"],
                    "uncertainties": proposal["uncertainties"],
                    "page": reading["region"]["page"],
                    "bbox": reading["region"]["bbox"],
                }
            )
        expected = sum(r.question_id == question.id for r in plan.regions)
        if incomplete or len(sources) != expected or not any(s["text"].strip() for s in sources):
            result, error = None, "INCOMPLETE_RECOGNITION"
        elif cap - exposure(session, actor) <= 0:
            result, error = None, "SHARED_BUDGET_LIMIT"
        else:
            result, error = trial_grader.generate(
                engine=session.get_bind().engine,
                actor=actor,
                run=run,
                settings=settings,
                question=question,
                sources=sources,
            )
        grade = {"question_id": question.id, "proposal": result, "error_code": error}
        report["grades"].append(grade)
        save_json(directory / f"grade-{index:03}.json", grade)
    totals = [g["proposal"]["proposed_total"] if g["proposal"] else None for g in report["grades"]]
    report["proposed_total"] = (
        str(sum(map(Decimal, totals), Decimal(0)))
        if totals and all(t is not None for t in totals)
        else None
    )
    report["maximum"] = str(rubric.max_points)
    report["workspace_budget_exposure_usd"] = str(exposure(session, actor))
    run = flow.scoped(session, actor, Run, run.id, lock=True)
    run.status = "COMPLETED"
    flow.audit(
        session,
        actor,
        "evaluation.completed",
        run.id,
        "Diagnostic results saved privately; no official grade, human confirmation or release",
        readings=len(report["readings"]),
        graded_questions=len(report["grades"]),
    )
    session.commit()
    save_json(directory / "report.json", report)
    return report
