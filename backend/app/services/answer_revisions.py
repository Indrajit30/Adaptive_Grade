"""Recover editable answer text without changing a submitted paper or paying to reread it."""

from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select

from backend.app.models import (
    AnswerSegment,
    DocumentUpload,
    File,
    RubricVersion,
    TranscriptionRequest,
)
from backend.app.services import documents, reading_suggestions, transcriptions
from backend.app.services import workflow as flow
from backend.app.storage.local import LocalStorage


def open_revision(session, actor, source):
    return session.scalar(
        select(DocumentUpload)
        .where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.assignment_id == source.assignment_id,
            DocumentUpload.rubric_version_id == source.rubric_version_id,
            DocumentUpload.file_id == source.file_id,
            DocumentUpload.state == "MAPPING_REQUIRED",
            DocumentUpload.extraction["answer_revision_of"].as_string() == str(source.id),
        )
        .order_by(DocumentUpload.created_at.desc())
        .limit(1)
    )


def readiness(session, actor, paper, segments=None):
    segments = (
        segments
        if segments is not None
        else list(
            session.scalars(
                select(AnswerSegment).where(
                    AnswerSegment.tenant_id == actor.tenant_id,
                    AnswerSegment.submission_id == paper.id,
                )
            )
        )
    )
    readable = [s for s in segments if s.answer_status == "answered" and s.text.strip()]
    scorable = readable or [s for s in segments if s.answer_status == "blank"]
    source = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.submission_id == paper.id,
        )
    )
    if scorable or source is None or (source.confirmation or {}).get("mode") == "automatic":
        return None
    revision = open_revision(session, actor, source)
    return {
        "reason": "ANSWER_TEXT_NOT_READY",
        "readable_answers": len(readable),
        "document_id": str(source.id),
        "prepared_document_id": str(revision.id) if revision else None,
        "can_prepare": paper.status not in {"GRADING", "APPROVED", "EXPORTED"}
        and not flow.get_settings().recovery_read_only,
    }


def prepare(session, actor, submission_id, key):
    paper = flow.submission_access(session, actor, submission_id, write=True)
    flow.assignment_access(session, actor, paper.assignment_id, write=True, instructor=True)
    if paper.status in {"GRADING", "APPROVED", "EXPORTED"}:
        raise flow.WorkflowError(
            409, "This paper cannot be prepared while grading or after approval"
        )
    source = session.scalar(
        select(DocumentUpload)
        .where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.submission_id == paper.id,
        )
        .with_for_update()
    )
    if source is None or source.state != "CONFIRMED":
        raise flow.WorkflowError(409, "This paper has no confirmed source document")
    rubric = flow.scoped(session, actor, RubricVersion, source.rubric_version_id)
    if rubric.state != "APPROVED":
        raise flow.WorkflowError(409, "This paper's pinned marking scheme must be approved")
    documents.original_bytes(session, actor, source)
    request_key = f"answers:{paper.id}:{key}"
    old = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.assignment_id == paper.assignment_id,
            DocumentUpload.idempotency_key == request_key,
        )
    ) or open_revision(session, actor, source)
    if old:
        return documents.view(session, actor, old)
    extraction = deepcopy(source.extraction)
    extraction.update(answer_revision_of=str(source.id), source_submission_id=str(paper.id))
    revision = DocumentUpload(
        tenant_id=actor.tenant_id,
        assignment_id=paper.assignment_id,
        rubric_version_id=source.rubric_version_id,
        file_id=source.file_id,
        idempotency_key=request_key,
        request_hash=source.request_hash,
        extraction=extraction,
    )
    session.add(revision)
    session.flush()
    drafts, _ = reading_suggestions.current(session, actor, source)
    checked = reading_suggestions.checked(session, actor, source)
    checked_by_region = {(c["question_id"], c["page"], tuple(c["bbox"])): c for c in checked}
    copied_regions = set()
    for draft in drafts:
        original = transcriptions.request_access(session, actor, UUID(draft["id"]))
        region = (draft["question_id"], draft["page"], tuple(draft["bbox"]))
        human = checked_by_region.get(region)
        proposal = deepcopy(draft["proposal"])
        if human:
            proposal.update(
                text=human["text"],
                status=human["status"],
                uncertainties=[],
                notes="Previously checked text copied as a draft; check it again.",
            )
        copy_request(
            session,
            actor,
            revision,
            original.crop_file_id,
            {
                k: v
                for k, v in original.crop_metadata.items()
                if k
                in {
                    "sha256",
                    "width",
                    "height",
                    "page",
                    "bbox",
                    "renderer",
                    "effective_dpi",
                }
            },
            draft["question_id"],
            draft["page"],
            draft["bbox"],
            proposal,
            original.model,
            source,
            original.id,
            human["id"] if human else None,
        )
        copied_regions.add(region)
    # Manually transcribed regions also remain drafts in the new revision, never fake approvals.
    for human in checked:
        region = (human["question_id"], human["page"], tuple(human["bbox"]))
        if region in copied_regions:
            continue
        image = transcriptions.crop(session, actor, source, human["page"], human["bbox"])
        assignment = flow.assignment_access(session, actor, paper.assignment_id)
        settings = flow.get_settings()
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
        proposal = {
            "region_id": "r0",
            "text": human["text"],
            "status": human["status"],
            "uncertainties": [],
            "notes": "Previously checked text; check again for this copy.",
            "flags": ["HUMAN_TRANSCRIPTION_CHECK_REQUIRED"],
        }
        copy_request(
            session,
            actor,
            revision,
            file.id,
            {k: v for k, v in image.items() if k != "png"},
            human["question_id"],
            human["page"],
            human["bbox"],
            proposal,
            "saved-human-text",
            source,
            None,
            human["id"],
        )
    flow.audit(
        session,
        actor,
        "answers.revision_prepared",
        revision.id,
        "Editable answer copy prepared from saved readings; no provider dispatch or approval",
        source_document_id=str(source.id),
        source_submission_id=str(paper.id),
    )
    session.commit()
    return documents.view(session, actor, revision)


def copy_request(
    session,
    actor,
    revision,
    crop_id,
    image,
    question,
    page,
    bbox,
    proposal,
    model,
    source,
    request_id,
    checked_id,
):
    origin = str(checked_id or request_id)
    metadata = {
        **image,
        "operation": "saved_reading_copy",
        "no_provider_dispatch": True,
        "source_document_id": str(source.id),
        "source_request_id": str(request_id) if request_id else None,
        "source_checked_id": str(checked_id) if checked_id else None,
    }
    row = TranscriptionRequest(
        created_at=datetime.now(UTC),
        tenant_id=actor.tenant_id,
        document_id=revision.id,
        requested_by=actor.user_id,
        crop_file_id=crop_id,
        question_id=question,
        page=page,
        bbox=list(bbox),
        crop_metadata=metadata,
        idempotency_key=f"saved:{origin}",
        request_hash=flow.digest(
            {"source": str(source.id), "origin": origin, "proposal": proposal}
        ),
        model=model,
        spend_cap_usd=Decimal("0.000001"),
        status="COMPLETED",
        proposal=proposal,
        finished_at=datetime.now(UTC),
    )
    session.add(row)
