"""Idempotent local-only seed; no inference or grading occurs."""

import hashlib
from pathlib import Path
from uuid import UUID

from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db import get_engine
from backend.app.domain.rubric import Rubric
from backend.app.models import Assignment, Course, Criterion, Question, RubricVersion, User

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "synthetic"
COURSE_ID = UUID("00000000-0000-0000-0000-000000000003")
ASSIGNMENT_ID = UUID("00000000-0000-0000-0000-000000000004")
RUBRIC_ID = UUID("00000000-0000-0000-0000-000000000005")


def seed(session: Session) -> None:
    settings = get_settings()
    if settings.app_env != "development" or not settings.dev_auth_enabled:
        raise ValueError("Seed is available only in local development with demo auth")
    tenant = settings.dev_tenant_id
    rubric = Rubric.model_validate_json((FIXTURES / "rubric.json").read_text())
    if session.get(User, settings.dev_user_id) is None:
        session.add(User(id=settings.dev_user_id, tenant_id=tenant, display_name="Demo Instructor"))
        session.flush()
    if session.get(Course, COURSE_ID) is None:
        session.add(
            Course(
                id=COURSE_ID,
                tenant_id=tenant,
                owner_id=settings.dev_user_id,
                title="Synthetic Statistics 101",
            )
        )
        session.flush()
    if session.get(Assignment, ASSIGNMENT_ID) is None:
        session.add(
            Assignment(
                id=ASSIGNMENT_ID,
                tenant_id=tenant,
                course_id=COURSE_ID,
                title="Synthetic Statistics Quiz",
                max_points=rubric.max_points,
            )
        )
        session.flush()
    if session.get(RubricVersion, RUBRIC_ID) is None:
        serialized = rubric.model_dump_json()
        session.add(
            RubricVersion(
                id=RUBRIC_ID,
                tenant_id=tenant,
                assignment_id=ASSIGNMENT_ID,
                content=rubric.model_dump(mode="json"),
                content_hash=hashlib.sha256(serialized.encode()).hexdigest(),
            )
        )
        session.flush()
        for question in rubric.questions:
            row = Question(
                tenant_id=tenant,
                rubric_version_id=RUBRIC_ID,
                external_id=question.id,
                question_type=question.type,
                max_points=question.max_points,
                rules=question.model_dump(mode="json"),
            )
            session.add(row)
            session.flush()
            for criterion in question.criteria:
                session.add(
                    Criterion(
                        tenant_id=tenant,
                        question_id=row.id,
                        external_id=criterion.id,
                        description=criterion.description,
                        max_points=criterion.max_points,
                        increment=criterion.increment,
                    )
                )
    session.commit()


if __name__ == "__main__":
    with Session(get_engine()) as session:
        seed(session)
    print("Synthetic course, assignment and DRAFT rubric ready. No grades or paid calls created.")
