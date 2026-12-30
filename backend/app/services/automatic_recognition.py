"""One durable step at a time: locate, read, conditionally escalate, then human review.

All paid work uses immutable TranscriptionRequests and the existing shared budget ledger.
Page-layout proposals carry an explicit operation discriminator and can never be confirmed
as answer text. Idempotent step keys survive a crash after dispatch without a second charge.
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.domain.documents import TranscriptionRequestCreate
from backend.app.models import (
    File,
    ProviderCall,
    RecognitionJob,
    RubricVersion,
    TranscriptionRequest,
)
from backend.app.providers.pricing import load_vision_price
from backend.app.services import documents, reading_suggestions, transcriptions
from backend.app.services import workflow as flow

POLICY_VERSION = "recognition-cascade-v3"
TERMINAL = {"REVIEW_REQUIRED", "FAILED", "CANCELLED"}
STOP_ERRORS = {
    "BUDGET_LIMIT",
    "PRICING_UNAVAILABLE",
    "LIVE_API_DISABLED",
    "VISION_DISABLED",
    "INPUT_TOKEN_COUNT_FAILED",
    "PROVIDER_USAGE_UNCERTAIN",
    "PROVIDER_REQUEST_PENDING",
    "PROVIDER_TIMEOUT",
    "PROVIDER_CONNECTION",
    "PROVIDER_ERROR",
    "PROVIDER_RATE_LIMIT",
}


def costs(session, job):
    calls = list(
        session.scalars(
            select(ProviderCall)
            .join(
                TranscriptionRequest,
                ProviderCall.transcription_request_id == TranscriptionRequest.id,
            )
            .where(
                ProviderCall.tenant_id == job.tenant_id,
                TranscriptionRequest.tenant_id == job.tenant_id,
                TranscriptionRequest.crop_metadata["job_id"].as_string() == str(job.id),
            )
        )
    )
    known = sum((c.usage_cost_usd or Decimal(0) for c in calls), Decimal(0))
    held = sum((c.reserved_usd for c in calls if c.usage_cost_usd is None), Decimal(0))
    return {
        "known_cost_usd": str(known),
        "held_cost_usd": str(held),
        "budget_used_usd": str(known + held),
        "provider_call_count": len(calls),
    }


def view(session, job):
    return {
        "id": str(job.id),
        "document_id": str(job.document_id),
        "status": job.status,
        "revision": job.revision,
        "spend_cap_usd": str(job.spend_cap_usd),
        "policy": job.policy,
        "progress": job.progress,
        "error_code": job.error_code,
        **costs(session, job),
    }


def access(session, actor, identifier):
    job = flow.scoped(session, actor, RecognitionJob, identifier)
    documents.access(session, actor, job.document_id)
    return job


def for_document(session, actor, document_id):
    documents.access(session, actor, document_id)
    job = session.scalar(
        select(RecognitionJob).where(
            RecognitionJob.tenant_id == actor.tenant_id, RecognitionJob.document_id == document_id
        )
    )
    return view(session, job) if job else None


def create(session, actor, document_id, data):
    doc = documents.access(session, actor, document_id, write=True)
    assignment = flow.assignment_access(
        session, actor, doc.assignment_id, write=True, instructor=True
    )
    payload = data.model_dump(mode="json")
    if data.model_profile == "auto":
        payload.pop("model_profile", None)
    if not data.layout_only:
        payload.pop("layout_only", None)
    if not data.ordered_pages:
        payload.pop("ordered_pages", None)
    fingerprint = flow.digest(payload)
    old = session.scalar(
        select(RecognitionJob).where(
            RecognitionJob.tenant_id == actor.tenant_id, RecognitionJob.document_id == doc.id
        )
    )
    if old:
        if old.idempotency_key == data.idempotency_key and old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Recognition key used with different authorization")
        return view(session, old)  # One job per paper; another click never dispatches twice.
    settings = flow.get_settings()
    if (
        settings.recovery_read_only
        or not settings.live_api_enabled
        or not settings.vision_transcription_enabled
    ):
        raise flow.WorkflowError(409, "AI handwriting reading is disabled on this server")
    if not data.allow_live or not data.content_authorized:
        raise flow.WorkflowError(422, "Confirm paid reading and permission to process this paper")
    if doc.state != "MAPPING_REQUIRED":
        raise flow.WorkflowError(409, "This paper's mapping is already confirmed")
    if data.spend_cap_usd > min(assignment.budget_limit_usd, settings.run_budget_usd):
        raise flow.WorkflowError(422, "Paper reading cap exceeds the workspace limit")
    file = flow.scoped(session, actor, File, doc.file_id)
    if file.mime not in {"application/pdf", "image/png", "image/jpeg"}:
        raise flow.WorkflowError(422, "Automatic handwriting reading supports PDF, JPG and PNG")
    models = settings.recognition_models or [
        settings.openai_vision_model,
        settings.visual_verification_model,
        *([settings.visual_final_model] if settings.visual_final_model else []),
    ]
    if data.model_profile == "typed-economy":
        models = [settings.openai_vision_model, settings.visual_verification_model]
    models = list(dict.fromkeys(models))
    for model in models:
        load_vision_price(model)
    rubric = flow.scoped(session, actor, RubricVersion, doc.rubric_version_id)
    if rubric.state != "APPROVED":
        raise flow.WorkflowError(409, "Confirm the marking rubric before reading a paper")
    job = RecognitionJob(
        tenant_id=actor.tenant_id,
        document_id=doc.id,
        requested_by=actor.user_id,
        source_hash=flow.digest({"file": file.sha256, "rubric": str(doc.rubric_version_id)}),
        idempotency_key=data.idempotency_key,
        request_hash=fingerprint,
        spend_cap_usd=data.spend_cap_usd,
        policy={
            "version": POLICY_VERSION,
            "models": models,
            **({"ordered_pages": True} if data.ordered_pages else {}),
            **({"layout_only": True} if data.layout_only else {}),
        },
        progress={
            "page_index": 0,
            "completed_pages": 0,
            "phase": "layout",
            "tier": 1,
            "region_index": 0,
            "regions": [],
            "previous": None,
            "flags": [],
            "page_count": len(doc.extraction["pages"]),
            "pages": [],
            "readings": [],
        },
    )
    session.add(job)
    session.flush()
    flow.audit(
        session,
        actor,
        "recognition.authorized",
        job.id,
        "Instructor authorized automatic question mapping and cascaded handwriting reading",
        cap=str(data.spend_cap_usd),
        policy=POLICY_VERSION,
    )
    session.commit()
    return view(session, job)


def cancel(session, actor, identifier):
    job = access(session, actor, identifier)
    doc = documents.access(session, actor, job.document_id, write=True)
    flow.assignment_access(session, actor, doc.assignment_id, write=True, instructor=True)
    if job.status not in TERMINAL:
        job.status, job.lease_token, job.lease_until = "CANCELLED", None, None
        flow.audit(
            session,
            actor,
            "recognition.cancelled",
            job.id,
            "Cancelled future reading steps; any dispatched call retains its cost",
        )
        session.commit()
    return view(session, job)


def needs_escalation(proposal):
    return (
        not proposal
        or proposal["status"] in {"ambiguous", "illegible", "crossed_out"}
        or bool(proposal.get("uncertainties") or "[unclear]" in proposal.get("text", "").lower())
    )


def uncertain_layout(proposal):
    return (
        not proposal
        or proposal["disposition"] == "unknown"
        or bool(
            proposal["warnings"]
            or any(
                r["uncertain"] or not r["question_id"] or not r["anchor"].strip()
                for r in proposal["regions"]
            )
        )
    )


def guard(session, job_id, token):
    session.expire_all()
    job = session.get(RecognitionJob, job_id)
    expiry = job.lease_until
    if expiry and expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    if (
        job.status != "PROCESSING"
        or job.lease_token != token
        or not expiry
        or expiry <= datetime.now(UTC)
    ):
        raise flow.WorkflowError(409, "Recognition worker lease is no longer current")
    return job


def request(session, actor, job, doc, progress, page, region, *, operation):
    tier = progress["tier"]
    step_key = f"recognition:{job.id}:{page}:{operation}:{progress['region_index']}:{tier}"
    old = session.scalar(
        select(TranscriptionRequest).where(
            TranscriptionRequest.tenant_id == actor.tenant_id,
            TranscriptionRequest.document_id == doc.id,
            TranscriptionRequest.idempotency_key == step_key,
        )
    )
    if old:
        # Never redispatch an interrupted request, even if its accounting outcome is unknown.
        return transcriptions.request_view(session, actor, old)
    remaining = (job.spend_cap_usd - Decimal(costs(session, job)["budget_used_usd"])).quantize(
        Decimal("0.000001"), rounding=ROUND_DOWN
    )
    if remaining <= 0:
        return {"proposal": None, "error_code": "BUDGET_LIMIT"}
    allowed = [
        q["id"]
        for q in flow.scoped(session, actor, RubricVersion, doc.rubric_version_id).content[
            "questions"
        ]
    ]
    data = TranscriptionRequestCreate(
        question_id=region["question_id"] if region else "__page_layout__",
        page=page,
        bbox=region["bbox"] if region else [0, 0, 1, 1],
        spend_cap_usd=remaining,
        idempotency_key=step_key,
        allow_live=True,
        content_authorized=True,
    )
    context = {
        "job_id": str(job.id),
        "lease_token": str(job.lease_token),
        "operation": operation,
        "tier": tier,
        "model": job.policy["models"][tier - 1],
        "allowed": allowed if operation == "page_layout" else [],
        "previous": progress["previous"] if operation == "page_layout" else None,
        "ordered_pages": job.policy.get("ordered_pages", False),
    }
    token = job.lease_token
    return transcriptions.create_request(
        session,
        actor,
        doc.id,
        data,
        automatic=context,
        dispatch_guard=lambda: guard(session, job.id, token),
    )


def finish_page(progress, page, disposition):
    progress["pages"].append({"page": page, "disposition": disposition})
    progress["page_index"] += 1
    progress["completed_pages"] += 1
    progress.update(phase="layout", tier=1, region_index=0, regions=[])


def step(session, actor, job, doc, progress):
    pages = doc.extraction["pages"]
    if progress["page_index"] >= len(pages):
        return "REVIEW_REQUIRED"
    page = pages[progress["page_index"]]["number"]
    if progress["phase"] == "layout":
        # Existing whole-page regions were explicitly selected by the human. Reuse their
        # mapping, not a human confirmation of their still-unverified AI text.
        existing, _ = reading_suggestions.current(session, actor, doc)
        wide = [
            r
            for r in existing
            if r["page"] == page
            and (r["bbox"][2] - r["bbox"][0]) * (r["bbox"][3] - r["bbox"][1]) >= 0.8
        ]
        if len(wide) == 1 and progress["tier"] == 1:
            if job.policy.get("layout_only"):
                progress["previous"] = wide[0]["question_id"]
                progress.setdefault("located_regions", []).append(
                    {"page": page, "question_id": wide[0]["question_id"], "bbox": wide[0]["bbox"]}
                )
                finish_page(progress, page, "questions")
                return "QUEUED"
            progress.update(
                phase="read",
                region_index=0,
                regions=[
                    {
                        "question_id": wide[0]["question_id"],
                        "bbox": wide[0]["bbox"],
                        "reuse_id": wide[0]["id"],
                    }
                ],
            )
            return "QUEUED"
        result = request(session, actor, job, doc, progress, page, None, operation="page_layout")
        proposal, error = result.get("proposal"), result.get("error_code")
        if job.policy.get("ordered_pages") and proposal:
            from backend.app.services.ordered_mapping import apply_order

            rubric = flow.scoped(session, actor, RubricVersion, doc.rubric_version_id)
            proposal = apply_order(
                proposal, progress["previous"], [q["id"] for q in rubric.content["questions"]]
            )
        if error in STOP_ERRORS:
            progress["flags"].append({"page": page, "code": error})
            return "REVIEW_REQUIRED"
        if uncertain_layout(proposal) and progress["tier"] < len(job.policy["models"]):
            progress["tier"] += 1
            return "QUEUED"
        if uncertain_layout(proposal):
            progress["flags"].append({"page": page, "code": "QUESTION_MAPPING_NEEDS_REVIEW"})
            finish_page(progress, page, "unknown")
        elif proposal["disposition"] != "questions":
            progress["flags"].append({"page": page, "code": "CHECK_SKIPPED_PAGE"})
            finish_page(progress, page, proposal["disposition"])
        else:
            if job.policy.get("layout_only"):
                progress["previous"] = proposal["regions"][-1]["question_id"]
                progress.setdefault("located_regions", []).extend(
                    {"page": page, **r} for r in proposal["regions"]
                )
                finish_page(progress, page, "questions")
            else:
                progress.update(phase="read", tier=1, regions=proposal["regions"], region_index=0)
        return "QUEUED"
    region = progress["regions"][progress["region_index"]]
    if region.get("reuse_id") and progress["tier"] == 1:
        row = transcriptions.request_access(session, actor, UUID(region["reuse_id"]))
        result = transcriptions.request_view(session, actor, row)
    else:
        result = request(
            session, actor, job, doc, progress, page, region, operation="transcription"
        )
    if result.get("error_code") in STOP_ERRORS:
        progress["flags"].append({"page": page, "code": result["error_code"]})
        return "REVIEW_REQUIRED"
    if needs_escalation(result.get("proposal")) and progress["tier"] < len(job.policy["models"]):
        region.setdefault("first_request_id", result.get("id"))
        progress["tier"] += 1
        return "QUEUED"
    if needs_escalation(result.get("proposal")):
        progress["flags"].append(
            {"page": page, "question_id": region["question_id"], "code": "HANDWRITING_NEEDS_REVIEW"}
        )
    progress["readings"].append(
        {
            "page": page,
            "question_id": region["question_id"],
            "request_id": result.get("id"),
            "first_request_id": region.get("first_request_id"),
            "tier": progress["tier"],
            "reused": bool(region.get("reuse_id") and progress["tier"] == 1),
            "human_review_required": True,
        }
    )
    progress["previous"] = region["question_id"]
    progress["tier"] = 1
    progress["region_index"] += 1
    if progress["region_index"] >= len(progress["regions"]):
        finish_page(progress, page, "questions")
    return "REVIEW_REQUIRED" if progress["page_index"] >= len(pages) else "QUEUED"


def process_one(engine, settings):
    if (
        settings.recovery_read_only
        or not settings.live_api_enabled
        or not settings.vision_transcription_enabled
    ):
        return False
    token = uuid4()
    with Session(engine) as session:
        job = session.scalar(
            select(RecognitionJob)
            .where(
                or_(
                    RecognitionJob.status == "QUEUED",
                    (RecognitionJob.status == "PROCESSING")
                    & (RecognitionJob.lease_until < datetime.now(UTC)),
                )
            )
            .order_by(RecognitionJob.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if not job:
            return False
        job.status, job.lease_token = "PROCESSING", token
        # One bounded SDK request plus crop work; retries are disabled in the SDK.
        job.lease_until = datetime.now(UTC) + timedelta(seconds=300)
        identifier, actor = job.id, Actor(job.tenant_id, job.requested_by)
        session.commit()
        try:
            doc = documents.access(session, actor, job.document_id, write=True)
            flow.assignment_access(session, actor, doc.assignment_id, write=True, instructor=True)
            file = flow.scoped(session, actor, File, doc.file_id)
            if doc.state != "MAPPING_REQUIRED" or job.source_hash != flow.digest(
                {"file": file.sha256, "rubric": str(doc.rubric_version_id)}
            ):
                raise flow.WorkflowError(409, "Recognition source is no longer current")
            progress = deepcopy(job.progress)
            status = step(session, actor, job, doc, progress)
            job = guard(session, identifier, token)
            job.progress, job.status = progress, status
            job.lease_token = job.lease_until = None
            if status == "REVIEW_REQUIRED":
                flow.audit(
                    session,
                    actor,
                    "recognition.ready_for_review",
                    job.id,
                    "Automatic reading finished; all mapping drafts require human confirmation",
                )
            session.commit()
        except Exception:
            session.rollback()
            job = session.get(RecognitionJob, identifier)
            if job.status == "PROCESSING" and job.lease_token == token:
                job.status, job.error_code = "FAILED", "READING_INTERRUPTED"
                job.lease_token = job.lease_until = None
                flow.audit(
                    session,
                    actor,
                    "recognition.failed",
                    job.id,
                    "Reading stopped; saved proposals and any budget holds remain available",
                )
                session.commit()
    return True
