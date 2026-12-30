from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.app.api.dependencies import Actor, require_course
from backend.app.config import get_settings
from backend.app.models import Assignment, Course, Criterion, RubricVersion, User
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, seed


def test_seed_is_idempotent(session):
    seed(session)
    seed(session)
    assert session.scalar(select(func.count()).select_from(User)) == 1
    assert session.scalar(select(func.count()).select_from(Criterion)) == 4
    assert session.scalar(select(RubricVersion.state)) == "DRAFT"
    assert session.get(Assignment, ASSIGNMENT_ID).status == "DRAFT"


def test_wrong_tenant_and_nonmember_are_denied(session):
    seed(session)
    settings = get_settings()
    owner = Actor(settings.dev_tenant_id, settings.dev_user_id)
    assert require_course(session, owner, COURSE_ID).id == COURSE_ID
    for actor in [Actor(uuid4(), owner.user_id), Actor(owner.tenant_id, uuid4())]:
        with pytest.raises(HTTPException) as exc:
            require_course(session, actor, COURSE_ID)
        assert exc.value.status_code == 404


def test_database_rejects_cross_tenant_reference(session):
    seed(session)
    session.add(Course(tenant_id=uuid4(), owner_id=get_settings().dev_user_id, title="Invalid"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_database_rejects_negative_max(session):
    seed(session)
    session.add(
        Assignment(
            tenant_id=get_settings().dev_tenant_id,
            course_id=COURSE_ID,
            title="Bad total",
            max_points=-1,
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
