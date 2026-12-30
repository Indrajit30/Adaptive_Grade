from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.app.domain.coding import CodeCriterionTests
from backend.app.domain.rubric import AnswerStatus, Contract, Rubric


class CourseCreate(Contract):
    title: str = Field(min_length=1, max_length=200, pattern=r"\S")


class AssignmentCreate(Contract):
    course_id: UUID
    title: str = Field(min_length=1, max_length=200, pattern=r"\S")
    kind: Literal["assignment", "exam"] = "assignment"
    max_points: Decimal = Field(gt=0, max_digits=8, decimal_places=2)
    budget_limit_usd: Decimal = Field(default=Decimal("5"), gt=0, max_digits=12, decimal_places=6)


class RubricEdit(Contract):
    expected_revision: int = Field(ge=1)
    rubric: Rubric


class Revision(Contract):
    expected_revision: int = Field(ge=1)


class WorkspaceEdit(Revision):
    title: str = Field(min_length=1, max_length=200, pattern=r"\S")


class AssignmentEdit(Revision):
    title: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"\S")
    max_points: Decimal | None = Field(default=None, gt=0, max_digits=8, decimal_places=2)


class WorkspaceDelete(Revision):
    confirmed: Literal[True]


class TypedAnswer(Contract):
    question_id: str = Field(min_length=1, max_length=80)
    status: AnswerStatus = AnswerStatus.ANSWERED
    text: str = Field(default="", max_length=20000)

    @model_validator(mode="after")
    def validate_text(self) -> "TypedAnswer":
        if self.status in {AnswerStatus.BLANK, AnswerStatus.MISSING} and self.text.strip():
            raise ValueError("Blank/missing answers cannot contain text")
        if self.status == AnswerStatus.ANSWERED and not self.text.strip():
            raise ValueError("Empty answers must be explicitly blank or missing")
        return self


class SubmissionCreate(Contract):
    pseudonym: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=1, max_length=120)
    answers: list[TypedAnswer] = Field(min_length=1, max_length=200)


class RunCreate(Contract):
    coding_tests: list[CodeCriterionTests] = Field(default_factory=list, max_length=40)
    model_profile: Literal["auto", "legacy", "typed-economy", "coding-economy", "handwritten"] = (
        "auto"
    )
    grading_style: Literal["normal", "lenient"] = "normal"
    routing_policy: Literal["legacy", "selective-v1", "selective-v2"] = "selective-v2"
    grading_model: str | None = Field(default=None, max_length=80)
    image_scope: Literal["crop", "full_page"] = "crop"
    max_visual_attempts: int = Field(default=3, ge=1, le=3)
    grading_strategy: Literal[
        "text_only", "direct_visual", "ocr_assisted_visual", "deterministic"
    ] = "text_only"
    question_ids: list[str] | None = Field(default=None, max_length=200)
    criterion_ids: dict[str, list[str]] | None = None
    force_reprocess: bool = False
    execution_mode: Literal["synchronous", "background", "visual_background"] = "synchronous"
    rubric_version_id: UUID
    submission_ids: list[UUID] = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=120)
    spend_cap_usd: Decimal = Field(default=Decimal("5"), gt=0, max_digits=12, decimal_places=6)
    provider: Literal["fake", "openai"] = "fake"
    allow_live: bool = False
    content_authorized: bool = False

    def compatible_payload(self):
        payload = self.model_dump(mode="json")
        for field, default in {
            "coding_tests": [],
            "model_profile": "auto",
            "grading_style": "normal",
            "routing_policy": "selective-v1",
            "grading_model": None,
            "image_scope": "crop",
            "max_visual_attempts": 2,
            "grading_strategy": "text_only",
            "question_ids": None,
            "criterion_ids": None,
            "force_reprocess": False,
        }.items():
            if payload.get(field) == default:
                payload.pop(field, None)
        return payload

    @model_validator(mode="after")
    def background_is_offline(self):
        if self.execution_mode == "background" and (
            self.provider != "fake" or self.allow_live or self.content_authorized
        ):
            raise ValueError("Background grading supports offline runs only")
        return self


class ReviewScore(Contract):
    id: str
    points: Decimal = Field(ge=0, max_digits=8, decimal_places=2)


class ReviewResolve(Contract):
    expected_revision: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    criteria: list[ReviewScore] = Field(min_length=1)


class ExportCreate(Contract):
    idempotency_key: str = Field(min_length=1, max_length=120)


class ReviewOpen(Revision):
    reason: str = Field(min_length=1, max_length=2000, pattern=r"\S")


class RubricAICreate(Contract):
    idempotency_key: str = Field(min_length=1, max_length=120)
    spend_cap_usd: Decimal = Field(default=Decimal("0.10"), gt=0, max_digits=12, decimal_places=6)
    allow_live: bool = False
    content_authorized: bool = False


class PaperRename(Contract):
    name: str = Field(min_length=1, max_length=80, pattern=r"\S")
    expected_revision: int = Field(ge=0)
