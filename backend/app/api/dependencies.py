from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db import get_session
from backend.app.models import Course, Membership, User


@dataclass(frozen=True)
class Actor:
    tenant_id: UUID
    user_id: UUID


def get_actor(session: Session = Depends(get_session)) -> Actor:
    settings = get_settings()
    if not settings.dev_auth_enabled or settings.app_env not in {"development", "test"}:
        raise HTTPException(401, "Authentication required")
    user = session.scalar(
        select(User).where(
            User.id == settings.dev_user_id, User.tenant_id == settings.dev_tenant_id
        )
    )
    if user is None:
        raise HTTPException(401, "Local demo user is missing; run make seed")
    return Actor(user.tenant_id, user.id)


def require_course(
    session: Session, actor: Actor, course_id: UUID, *, write: bool = False
) -> Course:
    query = select(Course).where(
        Course.id == course_id,
        Course.tenant_id == actor.tenant_id,
        Course.deleted_at.is_(None),
    )
    course = session.scalar(query.with_for_update() if write else query)
    if course is not None:
        if course.owner_id == actor.user_id:
            return course
        role = session.scalar(
            select(Membership.role).where(
                Membership.tenant_id == actor.tenant_id,
                Membership.course_id == course_id,
                Membership.user_id == actor.user_id,
            )
        )
        if role in (
            {"owner", "instructor", "grader"}
            if write
            else {"owner", "instructor", "grader", "viewer"}
        ):
            return course
    # Hide existence of resources outside the actor's permitted courses.
    raise HTTPException(404, "Course not found")
