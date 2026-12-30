from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor
from backend.app.db import get_session
from backend.app.domain.documents import RecognitionJobCreate
from backend.app.services import automatic_recognition as recognition

router = APIRouter(prefix="/api/v1")
CurrentActor = Annotated[Actor, Depends(get_actor)]
CurrentSession = Annotated[Session, Depends(get_session)]


@router.post("/documents/{identifier}/recognition-jobs", status_code=201)
def create(
    identifier: UUID, data: RecognitionJobCreate, actor: CurrentActor, session: CurrentSession
):
    return recognition.create(session, actor, identifier, data)


@router.get("/documents/{identifier}/recognition-job")
def current(identifier: UUID, actor: CurrentActor, session: CurrentSession):
    return recognition.for_document(session, actor, identifier)


@router.get("/recognition-jobs/{identifier}")
def detail(identifier: UUID, actor: CurrentActor, session: CurrentSession):
    return recognition.view(session, recognition.access(session, actor, identifier))


@router.post("/recognition-jobs/{identifier}/cancel")
def cancel(identifier: UUID, actor: CurrentActor, session: CurrentSession):
    return recognition.cancel(session, actor, identifier)
