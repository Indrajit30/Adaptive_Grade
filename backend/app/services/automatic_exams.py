"""Durable upload -> reading -> grading; only exceptions require human intervention.

Machine mappings carry source/request provenance, never human attestations. Existing
rubric, evidence, score validation, budget ledger and final approval gates still apply.
"""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.domain.documents import RecognitionJobCreate
from backend.app.domain.requests import RunCreate, SubmissionCreate, TypedAnswer
from backend.app.models import (
    AutomaticExam,
    DocumentUpload,
    File,
    ProviderCall,
    RecognitionJob,
    RubricVersion,
    Run,
    RunSubmission,
    Submission,
    TranscriptionRequest,
)
from backend.app.services import (
    automatic_recognition,
    documents,
    paper_archives,
    reading_suggestions,
    transcriptions,
)
from backend.app.services import workflow as flow
from backend.app.services.grading_policy import model_profile

TERMINAL = {"REVIEW_REQUIRED", "READY_FOR_APPROVAL", "FAILED"}


def cost(session, job):
    run_id = job.run_id or session.scalar(
        select(Run.id).where(
            Run.tenant_id == job.tenant_id, Run.idempotency_key == f"automatic:{job.id}"
        )
    )
    owners = select(TranscriptionRequest.id).where(
        TranscriptionRequest.tenant_id == job.tenant_id,
        TranscriptionRequest.document_id == job.document_id,
    )
    related_runs = (
        select(RunSubmission.run_id).where(
            RunSubmission.tenant_id == job.tenant_id,
            RunSubmission.submission_id == job.submission_id,
        )
        if job.submission_id
        else select(Run.id).where(Run.id == run_id)
    )
    calls = session.scalars(
        select(ProviderCall).where(
            ProviderCall.tenant_id == job.tenant_id,
            or_(
                ProviderCall.transcription_request_id.in_(owners),
                ProviderCall.run_id.in_(related_runs),
            ),
        )
    ).all()
    known = sum((c.usage_cost_usd or Decimal(0) for c in calls), Decimal(0))
    held = sum((c.reserved_usd for c in calls if c.usage_cost_usd is None), Decimal(0))
    return known, held


def marks_summary(session, job, paper):
    doc = session.get(DocumentUpload, job.document_id)
    rubric = session.get(RubricVersion, doc.rubric_version_id)
    maximum = Decimal(str(rubric.content["max_points"]))
    awarded, pending, has_marks = Decimal(0), Decimal(0), False
    decisions = flow.latest_decisions(session, paper) if paper else {}
    from backend.app.models import Question

    questions = session.scalars(
        select(Question).where(
            Question.tenant_id == job.tenant_id, Question.rubric_version_id == doc.rubric_version_id
        )
    )
    for question in questions:
        decision = decisions.get(question.id)
        scores = {c["id"]: c for c in decision.criterion_scores} if decision else {}
        for rule in question.rules["criteria"]:
            value = scores.get(rule["id"], {}).get("points")
            if value is None:
                pending += Decimal(str(rule["max_points"]))
            else:
                has_marks = True
                awarded += Decimal(str(value))
    return {
        "total": str(awarded) if has_marks and pending == 0 else None,
        "provisional_points": str(awarded) if has_marks else None,
        "max_points": str(maximum),
        "unresolved_maximum": str(pending),
    }


def view(session, job):
    known, held = cost(session, job)
    paper = session.get(Submission, job.submission_id) if job.submission_id else None
    run = session.get(Run, job.run_id) if job.run_id else None
    from backend.app.services.paper_labels import label_for_job

    label = label_for_job(session, job)
    recovered = bool(paper and job.status == "FAILED" and run and run.status == "COMPLETED")
    return {
        "id": str(job.id),
        "document_id": str(job.document_id),
        "pseudonym": label.name if label else job.pseudonym,
        "label_revision": label.revision if label else 0,
        **marks_summary(session, job, paper),
        "grading_style": (job.options or {}).get("grading_style", "normal"),
        "status": paper.status
        if paper and job.status in TERMINAL and (job.status != "FAILED" or recovered)
        else job.status,
        "submission_id": str(job.submission_id) if job.submission_id else None,
        "run_id": str(job.run_id) if job.run_id else None,
        "error_code": None if recovered else job.error_code,
        "recovered_from_failure": recovered,
        "spend_cap_usd": str(job.spend_cap_usd),
        "known_cost_usd": str(known),
        "held_cost_usd": str(held),
        "reading": automatic_recognition.view(
            session, session.get(RecognitionJob, job.reading_job_id)
        )
        if job.reading_job_id
        else None,
    }


def access(session, actor, identifier):
    job = flow.scoped(session, actor, AutomaticExam, identifier)
    documents.access(session, actor, job.document_id)
    return job


def create(session, actor, document_id, data, *, coding_options=None):
    doc = documents.access(session, actor, document_id, write=True)
    assignment = flow.assignment_access(
        session, actor, doc.assignment_id, write=True, instructor=True
    )
    settings = flow.get_settings()
    if (
        settings.recovery_read_only
        or not settings.live_api_enabled
        or not settings.vision_transcription_enabled
        or settings.llm_provider != "openai"
    ):
        raise flow.WorkflowError(409, "Automatic AI grading is disabled")
    if not data.allow_live or not data.content_authorized:
        raise flow.WorkflowError(
            422, "Authorize AI reading and grading within the paper spending limit"
        )
    if data.model_profile == "coding-economy" and not coding_options:
        raise flow.WorkflowError(422, "Use the coding upload form for source code")
    payload = data.model_dump(mode="json")
    if coding_options:
        payload["coding_request_hash"] = coding_options["request_hash"]
    if data.model_profile == "auto":
        payload.pop("model_profile", None)
    if not data.layout_only:
        payload.pop("layout_only", None)
    if not data.ordered_pages:
        payload.pop("ordered_pages", None)
    if data.grading_style == "normal":
        payload.pop("grading_style", None)
    if data.grading_strategy == "text_only":
        payload.pop("grading_strategy", None)
    old = session.scalar(
        select(AutomaticExam).where(
            AutomaticExam.tenant_id == actor.tenant_id, AutomaticExam.document_id == doc.id
        )
    )
    if old:
        if old.request_hash != flow.digest(payload):
            raise flow.WorkflowError(
                409, "This paper already has an authorized automatic grading job; open it instead"
            )
        return view(session, old)
    if doc.state != "MAPPING_REQUIRED":
        raise flow.WorkflowError(409, "Use an editable copy to regrade an existing paper")
    rubric = flow.scoped(session, actor, RubricVersion, doc.rubric_version_id)
    if rubric.state != "APPROVED":
        raise flow.WorkflowError(409, "Approve the marking scheme first")
    from backend.app.domain.rubric import Question as QuestionContract
    from backend.app.services.grading_policy import half_mark_question

    try:
        for value in rubric.content["questions"]:
            half_mark_question(QuestionContract.model_validate(value))
    except ValueError as exc:
        raise flow.WorkflowError(422, str(exc)) from exc
    if data.spend_cap_usd > min(settings.run_budget_usd, assignment.budget_limit_usd):
        raise flow.WorkflowError(422, "Paper limit exceeds the workspace spending limit")
    documents.original_bytes(session, actor, doc)
    strategy = data.grading_strategy
    if strategy == "auto":
        strategy = automatic_strategy(doc, rubric)
    job = AutomaticExam(
        tenant_id=actor.tenant_id,
        document_id=doc.id,
        requested_by=actor.user_id,
        pseudonym=data.pseudonym,
        idempotency_key=data.idempotency_key,
        request_hash=flow.digest(payload),
        options={
            "grading_style": data.grading_style,
            "ordered_pages": data.ordered_pages,
            "routing_policy": "selective-v2",
            "model_profile": model_profile(data.model_profile, strategy),
            **({"coding": coding_options} if coding_options else {}),
        },
        grading_strategy=(
            "text_only"
            if strategy in {"direct_visual", "ocr_assisted_visual"}
            and flow.scoped(session, actor, File, doc.file_id).mime.endswith(
                "wordprocessingml.document"
            )
            else strategy
        ),
        spend_cap_usd=data.spend_cap_usd,
    )
    session.add(job)
    session.flush()
    flow.audit(
        session,
        actor,
        "automatic_exam.authorized",
        job.id,
        "Authorized automatic source mapping and grading; final grade approval remains human",
        cap=str(data.spend_cap_usd),
    )
    session.commit()
    return view(session, job)


def automatic_strategy(doc, rubric):
    """Use extracted text only when every question maps to clean, readable text.

    An image-bearing page may have perfectly readable printed prompts while its
    handwritten responses have no text layer. Such pages always take the visual path.
    """
    answers, flags = documents.suggested_answers(
        doc.extraction, [q["id"] for q in rubric.content["questions"]]
    )
    risky = {
        "IMAGE_CONTENT_PRESENT",
        "NO_EXTRACTABLE_TEXT",
        "UNCERTAIN_CHARACTERS",
        "TEXT_OUTSIDE_VISIBLE_PAGE",
        "ANNOTATIONS_OR_FORM_FIELDS",
    }
    clear = all(
        p["text"].strip() and not risky.intersection(p["flags"]) for p in doc.extraction["pages"]
    )
    mapped = not flags and all(a["ranges"] and a["status"] == "answered" for a in answers)
    return "text_only" if clear and mapped else "ocr_assisted_visual"


def reuse_saved_readings(session, actor, doc):
    """Reuse only exact original bytes and the same approved rubric, retaining origin IDs."""
    current, _ = reading_suggestions.current(session, actor, doc)
    if current:
        return
    file = flow.scoped(session, actor, File, doc.file_id)
    candidates = session.scalars(
        select(DocumentUpload)
        .join(File, File.id == DocumentUpload.file_id)
        .where(
            DocumentUpload.tenant_id == actor.tenant_id,
            File.tenant_id == actor.tenant_id,
            DocumentUpload.assignment_id == doc.assignment_id,
            DocumentUpload.rubric_version_id == doc.rubric_version_id,
            DocumentUpload.id != doc.id,
            DocumentUpload.id.not_in(paper_archives.document_ids(actor.tenant_id)),
            File.sha256 == file.sha256,
            File.mime == file.mime,
        )
    )
    best, source = [], None
    for other in candidates:
        readings, _ = reading_suggestions.current(session, actor, other)
        if len(readings) > len(best):
            best, source = readings, other
    if not source:
        return
    documents.original_bytes(session, actor, source)
    from backend.app.services.answer_revisions import copy_request

    for reading in best:
        old = transcriptions.request_access(session, actor, UUID(reading["id"]))
        transcriptions.saved_crop(session, actor, old)
        copy_request(
            session,
            actor,
            doc,
            old.crop_file_id,
            {
                k: v
                for k, v in old.crop_metadata.items()
                if k in {"sha256", "width", "height", "page", "bbox", "renderer", "effective_dpi"}
            },
            old.question_id,
            old.page,
            old.bbox,
            old.proposal,
            old.model,
            source,
            old.id,
            None,
        )
    session.commit()


def unread_pages(doc, readings):
    return {
        p["number"]
        for p in doc.extraction["pages"]
        if (
            not p["text"].strip()
            or set(p["flags"])
            & {
                "IMAGE_CONTENT_PRESENT",
                "ANNOTATIONS_OR_FORM_FIELDS",
                "UNCERTAIN_CHARACTERS",
                "TEXT_OUTSIDE_VISIBLE_PAGE",
            }
        )
        and not any(r["page"] == p["number"] for r in readings)
    }


def machine_submission(session, actor, job, doc):
    if doc.submission_id:
        return doc.submission_id
    if (job.options or {}).get("model_profile") == "coding-economy":
        from backend.app.services.coding_papers import machine_submission as coding_submission

        return coding_submission(session, actor, job, doc)
    rubric = flow.scoped(session, actor, RubricVersion, doc.rubric_version_id)
    readings, failures = reading_suggestions.current(session, actor, doc)
    raw = documents.original_bytes(session, actor, doc)
    mime = doc.extraction.get("source_mime") or documents.source_mime(raw)
    pages = {p["number"]: p for p in doc.extraction["pages"]}
    suggested, mapping_flags = documents.suggested_answers(
        doc.extraction, [q["id"] for q in rubric.content["questions"]]
    )
    pending_pages = unread_pages(doc, readings)
    layout_flags = []
    if job.reading_job_id:
        reading_job = flow.scoped(session, actor, RecognitionJob, job.reading_job_id)
        if reading_job.policy.get("layout_only"):
            pending_pages -= {r["page"] for r in reading_job.progress.get("located_regions", [])}
        layout_flags = [
            f
            for f in reading_job.progress.get("flags", [])
            if f["code"] != "HANDWRITING_NEEDS_REVIEW"
        ]
    answers, sources = [], {}
    for q in rubric.content["questions"]:
        refs, machine, issues = [], [], []
        selected = [r for r in readings if r["question_id"] == q["id"]]
        if job.reading_job_id and job.grading_strategy != "text_only":
            reading_job = flow.scoped(session, actor, RecognitionJob, job.reading_job_id)
            refs.extend(
                {"page": r["page"], "bbox": r["bbox"], "excerpt": ""}
                for r in reading_job.progress.get("located_regions", [])
                if r["question_id"] == q["id"] and not any(v["page"] == r["page"] for v in selected)
            )
        for reading in selected:
            request = transcriptions.request_access(session, actor, UUID(reading["id"]))
            transcriptions.saved_crop(session, actor, request)
            proposal = reading["proposal"]
            refs.append(
                {"page": reading["page"], "bbox": reading["bbox"], "excerpt": proposal["text"]}
            )
            machine.append(
                {
                    "request_id": reading["id"],
                    "document_id": reading["document_id"],
                    "model": reading["model"],
                    "status": proposal["status"],
                }
            )
            if automatic_recognition.needs_escalation(proposal):
                issues.append("HANDWRITING_NEEDS_REVIEW")
        # Direct text mappings need no OCR or user clicks. Do not duplicate OCR on a page.
        mapping = next(a for a in suggested if a["question_id"] == q["id"])
        if not selected and set(mapping_flags) & {
            "UNKNOWN_QUESTION_HEADING",
            "REPEATED_QUESTION_HEADING",
            "AMBIGUOUS_QUESTION_LABELS",
        }:
            issues.append("SOURCE_MAPPING_REVIEW_REQUIRED")
        for region in mapping["ranges"]:
            if any(r["page"] == region["page"] for r in selected):
                continue
            from backend.app.domain.documents import SourceRange

            refs.append(
                documents.source_reference(
                    pages[region["page"]], SourceRange.model_validate(region)
                )
            )
        if pending_pages or layout_flags:
            issues.append("SOURCE_MAPPING_REVIEW_REQUIRED")
        if any(f["question_id"] == q["id"] for f in failures):
            issues.append("HANDWRITING_NEEDS_REVIEW")
        # Overlapping question regions need review.
        for ref in refs:
            if ref.get("bbox") and any(
                r["question_id"] != q["id"]
                and r["page"] == ref["page"]
                and max(ref["bbox"][0], r["bbox"][0]) < min(ref["bbox"][2], r["bbox"][2])
                and max(ref["bbox"][1], r["bbox"][1]) < min(ref["bbox"][3], r["bbox"][3])
                for r in readings
            ):
                issues.append("SOURCE_OVERLAP")
        refs.sort(key=lambda r: (r["page"], (r.get("bbox") or [0, 0])[1]))
        text = "\n".join(r["excerpt"] for r in refs if r.get("excerpt"))
        status = "ambiguous" if issues else "answered" if text.strip() else "missing"
        if len(text) > 20000:
            issues.append("ANSWER_TOO_LONG")
            text, status = text[:20000], "ambiguous"
        answers.append(TypedAnswer(question_id=q["id"], status=status, text=text))
        sources[q["id"]] = {
            "kind": "text"
            if mime == "text/plain"
            else "pdf"
            if mime == "application/pdf"
            else "docx"
            if mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            else "image",
            "document_id": str(doc.id),
            "file_sha256": doc.request_hash,
            "page_count": len(pages),
            "references": refs,
            "flags": list(dict.fromkeys(issues)),
            "mapping_mode": "automatic",
            "unassigned_pages": sorted(pending_pages),
            "machine_readings": machine,
            "human_verified": False,
            "automatic_exam_id": str(job.id),
        }
    # Metadata says who authorized the job, not that they checked every answer or page.
    doc.confirmation = {
        "mode": "automatic",
        "policy_version": "automatic-exam-v1",
        "job_id": str(job.id),
    }
    doc.confirmation_hash = flow.digest(doc.confirmation)
    result = flow.add_submission(
        session,
        actor,
        doc.assignment_id,
        SubmissionCreate(
            pseudonym=job.pseudonym, idempotency_key=f"automatic:{job.id}", answers=answers
        ),
        source_document=doc,
        source_references=sources,
        automatic_mapping=True,
    )
    return UUID(result["id"])


def advance(session, actor, job):
    doc = documents.access(session, actor, job.document_id, write=True)
    flow.assignment_access(session, actor, doc.assignment_id, write=True, instructor=True)
    if doc.state == "CONFIRMED" and (doc.confirmation or {}).get("job_id") == str(job.id):
        job.submission_id, job.status = doc.submission_id, "GRADING"
    if job.status in {"QUEUED", "READING"}:
        if doc.state != "MAPPING_REQUIRED":
            raise flow.WorkflowError(409, "Paper source was changed outside automatic grading")
        reuse_saved_readings(session, actor, doc)
        readings, _ = reading_suggestions.current(session, actor, doc)
        pinned = flow.scoped(session, actor, RubricVersion, doc.rubric_version_id)
        needs_layout = (
            job.grading_strategy in {"direct_visual", "ocr_assisted_visual"}
            and not readings
            and automatic_strategy(doc, pinned) != "text_only"
        )
        if (unread_pages(doc, readings) or needs_layout) and not job.reading_job_id:
            remaining = job.spend_cap_usd - sum(cost(session, job))
            if remaining <= 0:
                raise flow.WorkflowError(409, "Paper spending limit reached")
            reading = automatic_recognition.create(
                session,
                actor,
                doc.id,
                RecognitionJobCreate(
                    model_profile=(job.options or {}).get("model_profile", "legacy"),
                    ordered_pages=(job.options or {}).get("ordered_pages", False),
                    layout_only=job.grading_strategy in {"direct_visual", "ocr_assisted_visual"},
                    idempotency_key=f"automatic:{job.id}",
                    spend_cap_usd=(remaining * Decimal("0.6")).quantize(
                        Decimal("0.000001"), rounding=ROUND_DOWN
                    ),
                    allow_live=True,
                    content_authorized=True,
                ),
            )
            job.reading_job_id, job.status = UUID(reading["id"]), "READING"
            session.commit()
        if job.reading_job_id:
            reading_job = flow.scoped(session, actor, RecognitionJob, job.reading_job_id)
            if reading_job.status not in automatic_recognition.TERMINAL:
                return False
        job.submission_id = machine_submission(session, actor, job, doc)
        job.status = "GRADING"
        session.commit()
        return True
    # Stable run keys prevent a restart or repeated click from dispatching grading twice.
    run_key = f"automatic:{job.id}"
    old_run = session.scalar(
        select(Run).where(
            Run.tenant_id == actor.tenant_id,
            Run.assignment_id == doc.assignment_id,
            Run.idempotency_key == run_key,
        )
    )
    if old_run:
        job.run_id = old_run.id
        if old_run.status != "COMPLETED":
            if old_run.status == "GRADING":
                old_run.status, old_run.error_code = "FAILED", "AUTOMATIC_GRADING_INTERRUPTED"
                flow.submission_access(session, actor, job.submission_id).status = "FAILED"
            job.status, job.error_code = "FAILED", "GRADING_INTERRUPTED"
            job.lease_token = job.lease_until = None
            session.commit()
            return True
    else:
        remaining = (job.spend_cap_usd - sum(cost(session, job))).quantize(
            Decimal("0.000001"), rounding=ROUND_DOWN
        )
        if remaining <= 0:
            raise flow.WorkflowError(409, "Paper spending limit reached")
        result = flow.create_run(
            session,
            actor,
            doc.assignment_id,
            RunCreate(
                coding_tests=((job.options or {}).get("coding") or {}).get("tests", []),
                model_profile=(job.options or {}).get("model_profile", "legacy"),
                grading_style=(job.options or {}).get("grading_style", "normal"),
                routing_policy=(job.options or {}).get("routing_policy", "legacy"),
                rubric_version_id=doc.rubric_version_id,
                submission_ids=[job.submission_id],
                idempotency_key=run_key,
                spend_cap_usd=remaining,
                provider="openai",
                grading_strategy=job.grading_strategy,
                allow_live=True,
                content_authorized=True,
            ),
        )
        job.run_id = UUID(result["id"])
    paper = flow.submission_access(session, actor, job.submission_id)
    job.status = paper.status
    job.lease_token = job.lease_until = None
    flow.audit(
        session,
        actor,
        "automatic_exam.finished",
        job.id,
        "AI proposals ready; only flagged questions need intervention. "
        "Final approval remains human",
    )
    session.commit()
    return True


def process_one(engine, settings):
    if (
        settings.recovery_read_only
        or not settings.live_api_enabled
        or settings.llm_provider != "openai"
    ):
        return False
    with Session(engine) as session:
        now = datetime.now(UTC)
        job = session.scalar(
            select(AutomaticExam)
            .where(
                AutomaticExam.status.in_(["QUEUED", "READING", "GRADING"]),
                or_(AutomaticExam.lease_until.is_(None), AutomaticExam.lease_until < now),
            )
            .order_by(AutomaticExam.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if not job:
            return False
        actor, identifier, token = Actor(job.tenant_id, job.requested_by), job.id, uuid4()
        # Check current permissions inside advance so lost access stops the job durably.
        doc = session.get(DocumentUpload, job.document_id)
        rubric = session.get(RubricVersion, doc.rubric_version_id)
        # Bound the lease beyond all sequential question calls, including provider timeouts.
        coding_cases = sum(
            len(t["cases"]) for t in ((job.options or {}).get("coding") or {}).get("tests", [])
        )
        job.lease_token, job.lease_until = (
            token,
            now
            + timedelta(
                seconds=max(
                    300,
                    len(rubric.content["questions"])
                    * settings.openai_timeout_seconds
                    * 2  # Account for token-count preflight as well as inference.
                    * settings.visual_max_question_calls
                    + coding_cases * 50
                    + 60,
                )
            ),
        )
        session.commit()
        try:
            progressed = advance(session, actor, job)
            if job.status not in TERMINAL:
                job.lease_token = job.lease_until = None
                session.commit()
            return progressed
        except Exception:
            session.rollback()
            job = session.get(AutomaticExam, identifier)
            if job.status not in TERMINAL and job.lease_token == token:
                job.run_id = session.scalar(
                    select(Run.id).where(
                        Run.tenant_id == job.tenant_id, Run.idempotency_key == f"automatic:{job.id}"
                    )
                )
                job.status, job.error_code = "FAILED", "AUTOMATIC_GRADING_STOPPED"
                job.lease_token = job.lease_until = None
                flow.audit(
                    session,
                    actor,
                    "automatic_exam.stopped",
                    job.id,
                    "Automatic grading stopped; saved work and budget holds remain available",
                )
                session.commit()
            return True
