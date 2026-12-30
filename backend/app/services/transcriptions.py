"""Private image crops, durable AI proposals, and immutable human transcription records."""

import base64
import hashlib
from datetime import UTC, datetime

from sqlalchemy import select

from backend.app.domain.source_formats import DOCX_MIME
from backend.app.models import (
    ConfirmedTranscription,
    File,
    ProviderCall,
    RubricVersion,
    TranscriptionRequest,
)
from backend.app.providers import transcriber
from backend.app.services import budget, documents
from backend.app.services import workflow as flow
from backend.app.services.pdf_parser import recognition_image, run_document_worker
from backend.app.storage.local import LocalStorage


def validate_region(session, actor, document, data):
    file = flow.scoped(session, actor, File, document.file_id)
    if file.mime == DOCX_MIME:
        raise flow.WorkflowError(
            422, "DOCX uses extracted text; export PDF for region transcription"
        )
    rubric = flow.scoped(session, actor, RubricVersion, document.rubric_version_id)
    if data.question_id not in {q["id"] for q in rubric.content["questions"]}:
        raise flow.WorkflowError(422, "Unknown question for this PDF's pinned rubric")
    if data.page not in {p["number"] for p in document.extraction["pages"]}:
        raise flow.WorkflowError(422, "Region page does not exist")


def crop(session, actor, document, page, bbox, *, settings=None, high_resolution=False):
    if page not in {p["number"] for p in document.extraction["pages"]}:
        raise flow.WorkflowError(404, "Page not found")
    content = documents.original_bytes(session, actor, document)
    settings = settings or flow.get_settings()
    if high_resolution:
        rendered = recognition_image(content, settings, page=page, bbox=bbox, max_pixels=7500000)
        result = {
            **rendered["original"],
            "page": page,
            "bbox": list(bbox),
            "renderer": rendered["renderer"],
            "effective_dpi": rendered["effective_dpi"],
            "quality_flags": rendered["flags"],
        }
    else:
        result = run_document_worker(content, settings, page=page, bbox=bbox)
    result["png"] = base64.b64decode(result["png"], validate=True)
    if hashlib.sha256(result["png"]).hexdigest() != result["sha256"]:
        raise flow.WorkflowError(409, "Crop integrity check failed")
    return result


def request_access(session, actor, identifier):
    row = flow.scoped(session, actor, TranscriptionRequest, identifier)
    documents.access(session, actor, row.document_id)
    return row


def proposal(session, actor, row):
    if row.proposal:
        return row.proposal
    call = session.scalar(
        select(ProviderCall).where(
            ProviderCall.tenant_id == actor.tenant_id,
            ProviderCall.transcription_request_id == row.id,
        )
    )
    return call.result if call and call.status == "SUCCEEDED" else None


def request_view(session, actor, row):
    result = proposal(session, actor, row)
    return {
        "id": str(row.id),
        "document_id": str(row.document_id),
        "question_id": row.question_id,
        "page": row.page,
        "bbox": row.bbox,
        "model": row.model,
        "operation": row.crop_metadata.get("operation", "transcription"),
        "crop_metadata": row.crop_metadata,
        "status": "RECOVERABLE" if result and row.status != "COMPLETED" else row.status,
        "proposal": result,
        "error_code": row.error_code,
        **budget.totals(session, actor.tenant_id, transcription_request_id=row.id),
    }


def create_request(session, actor, document_id, data, *, automatic=None, dispatch_guard=None):
    """Automatic is server-owned job context, never accepted from HTTP request data.

    Layout calls use the same immutable crop/request/cost ledger. Their explicit operation
    discriminant prevents a layout proposal from ever becoming a confirmed transcription.
    """
    doc = documents.access(session, actor, document_id, write=True)
    assignment = flow.assignment_access(
        session, actor, doc.assignment_id, write=True, instructor=True
    )
    fingerprint = flow.digest(
        {
            "request": data.model_dump(mode="json"),
            "sha256": doc.request_hash,
            **({"automatic": automatic} if automatic else {}),
        }
    )
    old = session.scalar(
        select(TranscriptionRequest).where(
            TranscriptionRequest.tenant_id == actor.tenant_id,
            TranscriptionRequest.document_id == doc.id,
            TranscriptionRequest.idempotency_key == data.idempotency_key,
        )
    )
    if old:
        if old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Idempotency key used with another transcription request")
        return request_view(session, actor, old)
    if doc.state != "MAPPING_REQUIRED":
        raise flow.WorkflowError(409, "PDF mapping is already confirmed")
    if automatic and automatic["operation"] == "page_layout":
        if data.question_id != "__page_layout__":
            raise flow.WorkflowError(422, "Page-layout requests need the page operation identifier")
    else:
        validate_region(session, actor, doc, data)
    settings = flow.get_settings()
    if automatic:
        settings = settings.model_copy(
            update={
                "openai_vision_model": automatic["model"],
            }
        )
    if not settings.live_api_enabled or not settings.vision_transcription_enabled:
        raise flow.WorkflowError(409, "Paid vision transcription is disabled on this server")
    if not data.allow_live or not data.content_authorized:
        raise flow.WorkflowError(
            422, "Explicit paid-use and material-authorization acknowledgements are required"
        )
    if data.spend_cap_usd > min(assignment.budget_limit_usd, settings.run_budget_usd):
        raise flow.WorkflowError(
            422, "Transcription cap exceeds the assignment or server request limit"
        )
    image = crop(
        session,
        actor,
        doc,
        data.page,
        data.bbox,
        settings=settings,
        high_resolution=bool(automatic and automatic["tier"] >= 2),
    )
    if automatic:
        image.update(automatic)
    saved = LocalStorage(settings.storage_root, settings.max_upload_bytes).put(
        actor.tenant_id, assignment.course_id, image["png"]
    )
    file = File(
        tenant_id=actor.tenant_id,
        course_id=assignment.course_id,
        storage_key=saved.key,
        mime="image/png",
        sha256=saved.sha256,
        size_bytes=saved.size_bytes,
    )
    session.add(file)
    session.flush()
    row = TranscriptionRequest(
        created_at=datetime.now(UTC),
        tenant_id=actor.tenant_id,
        document_id=doc.id,
        requested_by=actor.user_id,
        crop_file_id=file.id,
        question_id=data.question_id,
        page=data.page,
        bbox=list(data.bbox),
        crop_metadata={k: v for k, v in image.items() if k != "png"},
        idempotency_key=data.idempotency_key,
        request_hash=fingerprint,
        model=settings.openai_vision_model,
        spend_cap_usd=data.spend_cap_usd,
    )
    session.add(row)
    session.flush()
    identifier = row.id
    flow.audit(
        session,
        actor,
        "transcription.requested",
        identifier,
        "Instructor authorized cropped-image transcription; source content authorized",
        crop_sha256=saved.sha256,
        cap=str(data.spend_cap_usd),
    )
    session.commit()
    try:
        if dispatch_guard:
            dispatch_guard()
        generate = transcriber.generate
        extra = {}
        if automatic and automatic["operation"] == "page_layout":
            from backend.app.providers import page_locator

            generate = page_locator.generate
            extra = {"allowed": automatic["allowed"], "previous": automatic["previous"]}
            if automatic.get("ordered_pages"):
                extra["ordered_pages"] = True
        result, error = generate(
            engine=session.get_bind().engine,
            tenant_id=actor.tenant_id,
            request_id=identifier,
            cap=data.spend_cap_usd,
            settings=settings,
            image=image,
            **extra,
        )
    except Exception:
        result, error = None, "TRANSCRIPTION_REQUEST_ERROR"
    row = session.get(TranscriptionRequest, identifier)
    row.status = "FAILED" if error else "COMPLETED"
    row.proposal, row.error_code, row.finished_at = result, error, datetime.now(UTC)
    flow.audit(
        session,
        actor,
        "transcription.proposed",
        identifier,
        "Transcription proposal recorded; human confirmation still required",
        status=row.status,
    )
    session.commit()
    return request_view(session, actor, row)


def confirmed_view(row):
    return {
        "id": str(row.id),
        "document_id": str(row.document_id),
        "question_id": row.question_id,
        "page": row.page,
        "bbox": row.bbox,
        "text": row.text,
        "status": row.status,
        "ai_request_id": str(row.ai_request_id) if row.ai_request_id else None,
        "reason": row.reason,
    }


def confirm(session, actor, document_id, data):
    doc = documents.access(session, actor, document_id, write=True)
    fingerprint = flow.digest(data.model_dump(mode="json"))
    old = session.scalar(
        select(ConfirmedTranscription).where(
            ConfirmedTranscription.tenant_id == actor.tenant_id,
            ConfirmedTranscription.document_id == doc.id,
            ConfirmedTranscription.idempotency_key == data.idempotency_key,
        )
    )
    if old:
        if old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Idempotency key used with another transcription")
        return confirmed_view(old)
    if doc.state != "MAPPING_REQUIRED":
        raise flow.WorkflowError(409, "PDF mapping is already confirmed")
    validate_region(session, actor, doc, data)
    documents.original_bytes(session, actor, doc)
    if data.ai_request_id:
        request = request_access(session, actor, data.ai_request_id)
        if (
            request.crop_metadata.get("operation") == "page_layout"
            or request.document_id != doc.id
            or request.question_id != data.question_id
            or request.page != data.page
            or request.bbox != list(data.bbox)
            or proposal(session, actor, request) is None
        ):
            raise flow.WorkflowError(
                422, "AI proposal does not match this document, question and region"
            )
    if data.status == "answered" and "[unclear]" in data.text.lower():
        raise flow.WorkflowError(
            422, "Resolve [unclear] markers or keep this transcription ambiguous"
        )
    row = ConfirmedTranscription(
        created_at=datetime.now(UTC),
        tenant_id=actor.tenant_id,
        document_id=doc.id,
        confirmed_by=actor.user_id,
        ai_request_id=data.ai_request_id,
        question_id=data.question_id,
        page=data.page,
        bbox=list(data.bbox),
        text=data.text,
        status=data.status,
        reason=data.reason,
        idempotency_key=data.idempotency_key,
        request_hash=fingerprint,
    )
    session.add(row)
    session.flush()
    flow.audit(
        session,
        actor,
        "transcription.confirmed",
        row.id,
        data.reason or "Human transcribed and checked the original answer region",
        method="vision_then_human" if data.ai_request_id else "manual",
        status=data.status,
    )
    session.commit()
    return confirmed_view(row)


def saved_crop(session, actor, row):
    doc = documents.access(session, actor, row.document_id)
    assignment = flow.assignment_access(session, actor, doc.assignment_id)
    file = flow.scoped(session, actor, File, row.crop_file_id)
    content = LocalStorage(
        flow.get_settings().storage_root, flow.get_settings().max_upload_bytes
    ).read(actor.tenant_id, assignment.course_id, file.storage_key)
    if (
        hashlib.sha256(content).hexdigest() != file.sha256
        or file.sha256 != row.crop_metadata["sha256"]
    ):
        raise flow.WorkflowError(409, "Stored crop integrity check failed")
    return content
