from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor
from backend.app.api.documents import PRIVATE_HEADERS
from backend.app.db import get_session
from backend.app.domain.documents import PageRegion, TranscriptionCreate, TranscriptionRequestCreate
from backend.app.models import ConfirmedTranscription, TranscriptionRequest
from backend.app.services import documents, transcriptions

router = APIRouter(prefix="/api/v1")


@router.post("/documents/{identifier}/region-preview")
def region_preview(
    identifier: UUID,
    data: PageRegion,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    row = documents.access(session, actor, identifier)
    return Response(
        transcriptions.crop(session, actor, row, data.page, data.bbox)["png"],
        media_type="image/png",
        headers=PRIVATE_HEADERS,
    )


@router.post("/documents/{identifier}/transcription-requests", status_code=201)
def request_transcription(
    identifier: UUID,
    data: TranscriptionRequestCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return transcriptions.create_request(session, actor, identifier, data)


@router.get("/documents/{identifier}/transcription-requests")
def requests(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    documents.access(session, actor, identifier)
    rows = session.scalars(
        select(TranscriptionRequest)
        .where(
            TranscriptionRequest.tenant_id == actor.tenant_id,
            TranscriptionRequest.document_id == identifier,
        )
        .order_by(TranscriptionRequest.created_at.desc())
        .limit(100)
    )
    return [
        transcriptions.request_view(session, actor, row)
        for row in rows
        if row.crop_metadata.get("operation") != "page_layout"
    ]


@router.get("/transcription-requests/{identifier}")
def request_detail(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    return transcriptions.request_view(
        session, actor, transcriptions.request_access(session, actor, identifier)
    )


@router.get("/transcription-requests/{identifier}/crop")
def request_crop(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    return Response(
        transcriptions.saved_crop(
            session, actor, transcriptions.request_access(session, actor, identifier)
        ),
        media_type="image/png",
        headers=PRIVATE_HEADERS,
    )


@router.post("/documents/{identifier}/transcriptions", status_code=201)
def confirm(
    identifier: UUID,
    data: TranscriptionCreate,
    actor: Actor = Depends(get_actor),
    session: Session = Depends(get_session),
):
    return transcriptions.confirm(session, actor, identifier, data)


@router.get("/documents/{identifier}/transcriptions")
def confirmed(
    identifier: UUID, actor: Actor = Depends(get_actor), session: Session = Depends(get_session)
):
    documents.access(session, actor, identifier)
    rows = session.scalars(
        select(ConfirmedTranscription)
        .where(
            ConfirmedTranscription.tenant_id == actor.tenant_id,
            ConfirmedTranscription.document_id == identifier,
        )
        .order_by(ConfirmedTranscription.created_at)
        .limit(500)
    )
    return [transcriptions.confirmed_view(row) for row in rows]
