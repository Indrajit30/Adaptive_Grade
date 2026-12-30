from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor
from backend.app.db import get_session
from backend.app.domain.grading_queue import GradingActionCreate
from backend.app.models import Run
from backend.app.services import grading_queue as queue
from backend.app.services import workflow as flow

router = APIRouter(prefix="/api/v1")


@router.get("/assignments/{assignment_id}/grading-runs")
def list_runs(
    assignment_id: UUID,
    response: Response,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    response.headers["Cache-Control"] = "private, no-store"
    flow.assignment_access(session, actor, assignment_id)
    rows = session.scalars(
        select(Run)
        .where(
            Run.tenant_id == actor.tenant_id,
            Run.assignment_id == assignment_id,
            Run.execution_mode == "background",
        )
        .order_by(Run.created_at.desc(), Run.id)
        .limit(50)
    )
    return [{"id": str(row.id), "created_at": row.created_at.isoformat()} for row in rows]


@router.get("/grading-jobs/{identifier}")
def job_detail(
    identifier: UUID,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    return queue.detail(session, actor, identifier)


@router.post("/grading-jobs/{identifier}/actions")
def job_action(
    identifier: UUID,
    data: GradingActionCreate,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    return queue.action(session, actor, identifier, data)


@router.post("/runs/{identifier}/cancel")
def cancel_run(
    identifier: UUID,
    data: GradingActionCreate,
    actor: Annotated[Actor, Depends(get_actor)],
    session: Annotated[Session, Depends(get_session)],
):
    return queue.action(session, actor, identifier, data, whole_run=True)
