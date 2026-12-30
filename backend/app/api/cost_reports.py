"""Private read-only testing exports; no new UI or billing mutations."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor, get_actor
from backend.app.api.documents import PRIVATE_HEADERS
from backend.app.db import get_session
from backend.app.services import cost_reports

router = APIRouter(prefix="/api/v1")
ActorDep = Annotated[Actor, Depends(get_actor)]
SessionDep = Annotated[Session, Depends(get_session)]


@router.get("/testing/costs")
def workspace_costs(actor: ActorDep, session: SessionDep):
    return cost_reports.workspace_report(session, actor)


@router.get("/testing/costs/{kind}.csv")
def workspace_csv(
    kind: Literal["assignments", "papers", "calls"], actor: ActorDep, session: SessionDep
):
    return Response(
        cost_reports.csv_report(cost_reports.workspace_report(session, actor), kind),
        media_type="text/csv",
        headers={
            **PRIVATE_HEADERS,
            "Content-Disposition": f'attachment; filename="{kind}-costs.csv"',
        },
    )


@router.get("/assignments/{assignment_id}/costs")
def assignment_costs(assignment_id: UUID, actor: ActorDep, session: SessionDep):
    return cost_reports.assignment_report(session, actor, assignment_id)
