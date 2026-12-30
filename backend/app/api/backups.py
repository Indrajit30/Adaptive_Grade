import os
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.api.dependencies import Actor, get_actor
from backend.app.db import get_session
from backend.app.domain.backups import BackupRequest, RestoreRequest
from backend.app.services import backups
from backend.app.services import workflow as flow

router = APIRouter(prefix="/api/v1/local-backups")
ActorDep = Annotated[Actor, Depends(get_actor)]
SessionDep = Annotated[Session, Depends(get_session)]


def context(session, actor):
    settings = flow.get_settings()
    backups.authorize(session, settings, actor)
    engine = session.get_bind()
    session.rollback()
    return engine, settings


@router.get("")
def list_backups(actor: ActorDep, session: SessionDep):
    _, settings = context(session, actor)
    return {
        "backups": backups.list_saved(settings, actor),
        "copies": backups.list_saved(settings, actor, copies=True),
        "max_archive_bytes": settings.backup_max_bytes,
    }


@router.post("", status_code=201)
def create_backup(data: BackupRequest, actor: ActorDep, session: SessionDep):
    engine, settings = context(session, actor)
    return backups.create(engine, settings, actor, data.idempotency_key)


@router.get("/{identifier}/download")
def download_backup(identifier: UUID, actor: ActorDep, session: SessionDep):
    _, settings = context(session, actor)
    path, data = backups.backup_path(settings, actor, identifier)
    if backups.digest_file(path) != data["sha256"]:
        raise flow.WorkflowError(422, "Saved archive checksum does not match")
    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"adaptivegrade-{identifier}.agbackup.zip",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/{identifier}/verify")
def verify_backup(identifier: UUID, actor: ActorDep, session: SessionDep):
    _, settings = context(session, actor)
    return backups.verify(settings, actor, identifier)


@router.post("/{identifier}/restore-copy", status_code=201)
def restore_copy(identifier: UUID, data: RestoreRequest, actor: ActorDep, session: SessionDep):
    engine, settings = context(session, actor)
    return backups.restore_copy(engine, settings, actor, identifier, data.idempotency_key)


@router.post("/import", status_code=201)
async def import_backup(
    request: Request,
    actor: ActorDep,
    session: SessionDep,
    idempotency_key: str = Header(min_length=1, max_length=120),
):
    engine, settings = await run_in_threadpool(context, session, actor)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() not in {
        "application/zip",
        "application/octet-stream",
    }:
        raise flow.WorkflowError(415, "Upload an AdaptiveGrade backup ZIP archive")
    root, _ = backups.roots(settings)
    incoming = root / (".incoming-" + str(uuid4()))
    fd = os.open(incoming, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    size = 0
    try:
        with os.fdopen(fd, "wb") as target:
            async for chunk in request.stream():
                size += len(chunk)
                if size > settings.backup_max_bytes:
                    raise flow.WorkflowError(413, "Backup upload exceeds the configured limit")
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        return await run_in_threadpool(
            backups.import_archive, engine, settings, actor, Path(incoming), idempotency_key
        )
    finally:
        incoming.unlink(missing_ok=True)
