from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.api.dependencies import Actor, get_actor
from backend.app.api.documents import PRIVATE_HEADERS
from backend.app.db import get_session
from backend.app.domain.requests import RubricAICreate
from backend.app.domain.rubric import Contract
from backend.app.models import File, RubricAIRequest, RubricImport
from backend.app.services import rubric_ai
from backend.app.services import rubric_imports as service
from backend.app.services import workflow as flow
from backend.app.services.documents import original_bytes
from backend.app.services.pdf_parser import run_pdf_worker

router = APIRouter(prefix="/api/v1")


class UploadedRubricUse(Contract):
    import_id: UUID
    expected_max_points: Decimal | None = Field(default=None, gt=0, max_digits=8, decimal_places=2)


@router.post("/assignments/{assignment_id}/use-uploaded-rubric")
def use_uploaded_rubric(
    assignment_id: UUID,
    data: UploadedRubricUse,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    from backend.app.services.quick_rubric import use_upload

    return use_upload(
        session, actor, assignment_id, data.import_id, expected_max_points=data.expected_max_points
    )


@router.post(
    "/assignments/{assignment_id}/rubric-imports",
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                mime: {"schema": {"type": "string", "format": "binary"}}
                for mime in ("application/pdf", "text/plain")
            },
        }
    },
)
async def upload(
    assignment_id: UUID,
    request: Request,
    idempotency_key: str = Header(min_length=1, max_length=120),
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    await run_in_threadpool(flow.assignment_access, session, actor, assignment_id, write=True)
    mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if mime not in {"application/pdf", "text/plain"}:
        raise flow.WorkflowError(415, "Upload a PDF or UTF-8 text marking scheme")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > flow.get_settings().max_upload_bytes:
            raise flow.WorkflowError(413, "Marking scheme exceeds the upload size limit")
        content.extend(chunk)
    return await run_in_threadpool(
        service.upload, session, actor, assignment_id, bytes(content), idempotency_key, mime
    )


@router.get("/assignments/{assignment_id}/rubric-imports")
def listing(
    assignment_id: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    flow.assignment_access(session, actor, assignment_id)
    rows = session.scalars(
        select(RubricImport)
        .where(
            RubricImport.tenant_id == actor.tenant_id, RubricImport.assignment_id == assignment_id
        )
        .order_by(RubricImport.created_at.desc())
        .limit(50)
    )
    return [
        {"id": str(row.id), "sha256": row.request_hash, "page_count": len(row.extraction["pages"])}
        for row in rows
    ]


@router.get("/rubric-imports/{identifier}")
def detail(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    row = service.access(session, actor, identifier)
    assignment = flow.assignment_access(session, actor, row.assignment_id)
    return service.view(row, maximum=assignment.max_points)


@router.get("/rubric-imports/{identifier}/source")
def source(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    row = service.access(session, actor, identifier)
    file = flow.scoped(session, actor, File, row.file_id)
    suffix = "txt" if file.mime == "text/plain" else "pdf"
    return Response(
        original_bytes(session, actor, row),
        media_type=file.mime,
        headers={
            **PRIVATE_HEADERS,
            "Content-Disposition": f'attachment; filename="original-marking-scheme.{suffix}"',
        },
    )


@router.get("/rubric-imports/{identifier}/pages/{page}/preview")
def preview(
    identifier: UUID,
    page: int,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    row = service.access(session, actor, identifier)
    if page not in {p["number"] for p in row.extraction["pages"]}:
        raise flow.WorkflowError(404, "Page not found")
    return Response(
        run_pdf_worker(
            original_bytes(session, actor, row),
            flow.get_settings(),
            page=page,
            source_type=flow.scoped(session, actor, File, row.file_id).mime,
        ),
        media_type="image/png",
        headers=PRIVATE_HEADERS,
    )


@router.post("/rubric-imports/{identifier}/ai-drafts", status_code=201)
def create_ai_draft(
    identifier: UUID,
    data: RubricAICreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return rubric_ai.create(session, actor, identifier, data)


@router.get("/rubric-imports/{identifier}/ai-drafts")
def ai_drafts(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    service.access(session, actor, identifier)
    rows = session.scalars(
        select(RubricAIRequest)
        .where(
            RubricAIRequest.tenant_id == actor.tenant_id, RubricAIRequest.import_id == identifier
        )
        .order_by(RubricAIRequest.created_at.desc())
        .limit(50)
    )
    return [rubric_ai.view(session, actor, row) for row in rows]


@router.get("/rubric-ai-drafts/{identifier}")
def ai_draft_detail(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    return rubric_ai.view(session, actor, rubric_ai.access(session, actor, identifier))
