"""Private, durable local PDF intake endpoints."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.api.dependencies import Actor, get_actor
from backend.app.db import get_session
from backend.app.domain.intake import BatchCreate, IntakeActionCreate
from backend.app.models import IntakeBatch
from backend.app.services import intake
from backend.app.services import workflow as flow

router = APIRouter(prefix="/api/v1")


def private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


@router.post("/assignments/{assignment_id}/intake-batches", status_code=201)
def create_batch(
    assignment_id: UUID,
    data: BatchCreate,
    response: Response,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    private(response)
    return intake.create_batch(session, actor, assignment_id, data)


@router.get("/assignments/{assignment_id}/intake-batches")
def list_batches(
    assignment_id: UUID,
    response: Response,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    private(response)
    flow.assignment_access(session, actor, assignment_id)
    rows = session.scalars(
        select(IntakeBatch)
        .where(IntakeBatch.tenant_id == actor.tenant_id, IntakeBatch.assignment_id == assignment_id)
        .order_by(IntakeBatch.created_at.desc(), IntakeBatch.id)
        .limit(50)
    )
    return [{"id": str(row.id), "created_at": row.created_at.isoformat()} for row in rows]


@router.get("/intake-batches/{identifier}")
def batch_detail(
    identifier: UUID,
    response: Response,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    private(response)
    return intake.view(session, actor, intake.batch_access(session, actor, identifier))


@router.get("/intake-jobs/{identifier}")
def job_detail(
    identifier: UUID,
    response: Response,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    private(response)
    return intake.detail(session, actor, identifier)


@router.post("/intake-jobs/{identifier}/file", status_code=202)
async def upload_file(
    identifier: UUID,
    request: Request,
    response: Response,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    private(response)
    await run_in_threadpool(intake.job_access, session, actor, identifier, write=True)
    # End the authorization transaction before streaming; reauthorize and lock on commit.
    session.rollback()
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/pdf":
        return await run_in_threadpool(
            intake.fail_upload,
            session,
            actor,
            identifier,
            "INVALID_MIME",
            "This endpoint accepts application/pdf only",
            415,
        )
    content = bytearray()
    limit = flow.get_settings().max_upload_bytes
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            return await run_in_threadpool(
                intake.fail_upload,
                session,
                actor,
                identifier,
                "UPLOAD_LIMIT",
                "PDF exceeds the upload size limit",
                413,
            )
        content.extend(chunk)
    return await run_in_threadpool(intake.upload, session, actor, identifier, bytes(content))


@router.post("/intake-jobs/{identifier}/actions")
def job_action(
    identifier: UUID,
    data: IntakeActionCreate,
    response: Response,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    private(response)
    return intake.action(session, actor, identifier, data)
