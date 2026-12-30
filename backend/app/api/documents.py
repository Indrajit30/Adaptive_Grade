import hashlib
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.api.dependencies import Actor, get_actor
from backend.app.db import get_session
from backend.app.domain.coding import CodingPaperCreate
from backend.app.domain.documents import (
    AnswerRevisionCreate,
    AutomaticExamCreate,
    DocumentConfirmation,
    DocumentPreparation,
    SourceCorrectionCreate,
)
from backend.app.domain.requests import PaperRename
from backend.app.domain.source_formats import SUBMISSION_MIMES, source_mime
from backend.app.models import DocumentUpload, File, TranscriptionRequest
from backend.app.services import documents, paper_archives, scan_preparation
from backend.app.services import workflow as flow
from backend.app.storage.local import LocalStorage

router = APIRouter(prefix="/api/v1")
PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


@router.get("/coding/status")
def coding_status(actor: Actor = Depends(get_actor)):
    from backend.app.graders.code_runner import available

    return {
        "language": "python",
        "runner_available": available(flow.get_settings()),
        "review_models": [
            flow.get_settings().openai_model,
            flow.get_settings().visual_verification_model,
        ],
    }


@router.get("/assignments/{identifier}/coding-tests")
def coding_tests(
    identifier: UUID,
    rubric_version_id: UUID,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services.coding_papers import saved_tests

    return saved_tests(session, actor, identifier, rubric_version_id)


@router.post("/assignments/{identifier}/coding-papers", status_code=201)
def coding_paper(
    identifier: UUID,
    data: CodingPaperCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services.coding_papers import create

    return create(session, actor, identifier, data)


@router.get("/source-images/{identifier}")
def source_image(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    from backend.app.services.visual_sources import detail

    return Response(
        detail(session, actor, identifier), media_type="image/png", headers=PRIVATE_HEADERS
    )


@router.post("/submissions/{identifier}/source-corrections", status_code=201)
def source_correction(
    identifier: UUID,
    data: SourceCorrectionCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services.visual_regrading import correct

    return correct(session, actor, identifier, data)


@router.post("/documents/{identifier}/automatic-exams", status_code=201)
def start_automatic_exam(
    identifier: UUID,
    data: AutomaticExamCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services import automatic_exams

    return automatic_exams.create(session, actor, identifier, data)


@router.patch("/automatic-exams/{identifier}/label")
def rename_paper(
    identifier: UUID,
    data: PaperRename,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services.paper_labels import rename

    return rename(session, actor, identifier, data)


@router.get("/automatic-exams/{identifier}")
def automatic_exam_detail(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    from backend.app.services import automatic_exams

    return automatic_exams.view(session, automatic_exams.access(session, actor, identifier))


@router.get("/assignments/{identifier}/automatic-exams")
def automatic_exam_list(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    from backend.app.models import AutomaticExam
    from backend.app.services import automatic_exams

    flow.assignment_access(session, actor, identifier)
    rows = session.scalars(
        select(AutomaticExam)
        .join(DocumentUpload, DocumentUpload.id == AutomaticExam.document_id)
        .where(
            AutomaticExam.tenant_id == actor.tenant_id,
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.assignment_id == identifier,
            DocumentUpload.id.not_in(paper_archives.document_ids(actor.tenant_id)),
        )
        .order_by(AutomaticExam.created_at.desc())
        .limit(100)
    )
    return [automatic_exams.view(session, job) for job in rows]


@router.post("/submissions/{identifier}/answer-revision", status_code=201)
def prepare_answer_revision(
    identifier: UUID,
    data: AnswerRevisionCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services import answer_revisions

    return answer_revisions.prepare(session, actor, identifier, data.idempotency_key)


@router.post("/assignments/{assignment_id}/prepared-documents", status_code=201)
def prepare_document(
    assignment_id: UUID,
    data: DocumentPreparation,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return scan_preparation.prepare(session, actor, assignment_id, data)


@router.post(
    "/assignments/{assignment_id}/documents",
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                mime: {"schema": {"type": "string", "format": "binary"}}
                for mime in SUBMISSION_MIMES
            },
        }
    },
)
async def upload_document(
    assignment_id: UUID,
    request: Request,
    idempotency_key: str = Header(min_length=1, max_length=120),
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    await run_in_threadpool(documents.authorize_upload, session, actor, assignment_id)
    mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if mime not in SUBMISSION_MIMES:
        raise flow.WorkflowError(415, "Upload a PDF, JPG, PNG or DOCX file")
    limit = flow.get_settings().max_upload_bytes
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            raise flow.WorkflowError(413, "Document exceeds the upload size limit")
        content.extend(chunk)
    if (mime == "text/plain" and source_mime(content) is not None) or (
        mime != "text/plain" and source_mime(content) != mime
    ):
        raise flow.WorkflowError(415, "File content does not match its declared format")
    return await run_in_threadpool(
        documents.upload,
        session,
        actor,
        assignment_id,
        bytes(content),
        idempotency_key,
        text_source=mime == "text/plain",
    )


@router.get("/documents/{document_id}")
def document_detail(
    document_id: UUID,
    response: Response,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    response.headers.update(PRIVATE_HEADERS)
    return documents.view(session, actor, documents.access(session, actor, document_id))


@router.post("/documents/{document_id}/confirm", status_code=201)
def confirm_mapping(
    document_id: UUID,
    data: DocumentConfirmation,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return documents.confirm(session, actor, document_id, data)


@router.get("/assignments/{assignment_id}/documents")
def pending_documents(
    assignment_id: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    flow.assignment_access(session, actor, assignment_id)
    rows = list(
        session.scalars(
            select(DocumentUpload)
            .where(
                DocumentUpload.tenant_id == actor.tenant_id,
                DocumentUpload.assignment_id == assignment_id,
                DocumentUpload.id.not_in(paper_archives.document_ids(actor.tenant_id)),
                DocumentUpload.state == "MAPPING_REQUIRED",
            )
            .order_by(DocumentUpload.created_at.desc())
            .limit(50)
        )
    )
    from sqlalchemy import func

    counts = dict(
        session.execute(
            select(TranscriptionRequest.document_id, func.count())
            .where(
                TranscriptionRequest.tenant_id == actor.tenant_id,
                TranscriptionRequest.document_id.in_([row.id for row in rows]),
                TranscriptionRequest.status == "COMPLETED",
                func.coalesce(
                    TranscriptionRequest.crop_metadata["operation"].as_string(), "transcription"
                )
                != "page_layout",
            )
            .group_by(TranscriptionRequest.document_id)
        ).all()
    )
    return [
        {
            "id": str(row.id),
            "revision": row.revision,
            "page_count": len(row.extraction["pages"]),
            "created_at": row.created_at.isoformat(),
            "saved_readings": counts.get(row.id, 0),
        }
        for row in rows
    ]


@router.get("/documents/{document_id}/source")
def document_source(
    document_id: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    row = documents.access(session, actor, document_id)
    file = flow.scoped(session, actor, File, row.file_id)
    suffix = SUBMISSION_MIMES.get(file.mime, "bin")
    name = "prepared-submission" if row.extraction.get("preparation") else "original-submission"
    return Response(
        documents.original_bytes(session, actor, row),
        media_type=file.mime,
        headers={
            **PRIVATE_HEADERS,
            "Content-Disposition": f'attachment; filename="{name}.{suffix}"',
        },
    )


@router.get("/documents/{document_id}/pages/{page}/preview")
def document_preview(
    document_id: UUID,
    page: int,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return Response(
        documents.preview(session, actor, document_id, page),
        media_type="image/png",
        headers=PRIVATE_HEADERS,
    )


@router.get("/submissions/{submission_id}/source")
def original_source(
    submission_id: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    submission = flow.submission_access(session, actor, submission_id)
    assignment = flow.assignment_access(session, actor, submission.assignment_id)
    file = flow.scoped(session, actor, File, submission.file_id)
    document = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.submission_id == submission.id,
        )
    )
    content = LocalStorage(
        flow.get_settings().storage_root, flow.get_settings().max_upload_bytes
    ).read(
        actor.tenant_id,
        assignment.course_id,
        file.storage_key,
    )
    if hashlib.sha256(content).hexdigest() != file.sha256:
        raise flow.WorkflowError(409, "Stored source integrity check failed")
    if document is not None:
        content = documents.original_bytes(session, actor, document)
    suffix = SUBMISSION_MIMES.get(file.mime, "json")
    name = (
        "prepared-submission"
        if document and document.extraction.get("preparation")
        else "original-submission"
    )
    return Response(
        content,
        media_type=file.mime,
        headers={
            **PRIVATE_HEADERS,
            "Content-Disposition": f'attachment; filename="{name}.{suffix}"',
        },
    )


@router.get("/submissions/{submission_id}/pages/{page}/preview")
def submission_preview(
    submission_id: UUID,
    page: int,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    flow.submission_access(session, actor, submission_id)
    document = session.scalar(
        select(DocumentUpload).where(
            DocumentUpload.tenant_id == actor.tenant_id,
            DocumentUpload.submission_id == submission_id,
        )
    )
    if document is None:
        raise flow.WorkflowError(404, "This submission has no document source")
    return Response(
        documents.preview(session, actor, document.id, page),
        media_type="image/png",
        headers=PRIVATE_HEADERS,
    )
