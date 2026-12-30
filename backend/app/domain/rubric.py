from decimal import Decimal
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AnswerStatus(StrEnum):
    ANSWERED = "answered"
    BLANK = "blank"
    MISSING = "missing"
    AMBIGUOUS = "ambiguous"
    ILLEGIBLE = "illegible"
    CROSSED_OUT = "crossed_out"


class Policy(Contract):
    within_question_follow_through: bool = False
    show_work: bool = False
    follow_through: bool = False
    alternative_methods: bool = False
    require_units: bool = False


class MathInput(Contract):
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
    value: Decimal = Field(allow_inf_nan=False)
    question_id: str | None = None
    answer_label: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_]{0,31}$")

    @model_validator(mode="after")
    def validate_input(self):
        from backend.app.domain.math_expression import bounded

        bounded(self.value)
        if self.answer_label is not None and self.question_id is None:
            raise ValueError("An answer label requires a source question")
        return self


class MathCheck(Contract):
    mode: Literal["value", "method", "calculation"] = "value"
    answer_label: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
    expected_value: Decimal | None = Field(default=None, allow_inf_nan=False)
    expressions: list[str] = Field(default_factory=list, max_length=10)
    inputs: list[MathInput] = Field(default_factory=list, max_length=32)
    abs_tol: Decimal = Field(default=Decimal("0"), ge=0, allow_inf_nan=False)
    rel_tol: Decimal = Field(default=Decimal("0"), ge=0, allow_inf_nan=False)
    units: str | None = Field(
        default=None, min_length=1, max_length=24, pattern=r"^[A-Za-z%°µμ/²³^0-9_. -]+$"
    )

    @model_validator(mode="after")
    def validate_check(self):
        from backend.app.domain.math_expression import bounded, parse

        for value in (self.abs_tol, self.rel_tol):
            bounded(value)
        if self.expected_value is not None:
            bounded(self.expected_value)
        if len({i.name for i in self.inputs}) != len(self.inputs):
            raise ValueError("Duplicate mathematical input names")
        if self.mode == "value":
            if (self.expected_value is None) == (not self.expressions):
                raise ValueError("Value checks require either an expected value or expressions")
        elif not self.expressions or self.expected_value is not None:
            raise ValueError("Method/calculation checks require approved expressions")
        if self.mode == "method" and self.units:
            raise ValueError("Units belong on a value/calculation criterion")
        if self.units is not None:
            self.units = self.units.strip()
            if not self.units:
                raise ValueError("Units cannot be blank")
        names = {i.name for i in self.inputs}
        used = set()
        for expression in self.expressions:
            node = parse(expression)
            used.update(node.variables())
            if not node.variables().issubset(names):
                raise ValueError("Unknown approved expression input")
            node.calculate({i.name: i.value for i in self.inputs})
        if used != names:
            raise ValueError("Inputs must be used by an approved expression")
        return self


class Criterion(Contract):
    math_check: MathCheck | None = None
    id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    description: str = Field(min_length=1)
    max_points: Decimal = Field(gt=0, max_digits=8, decimal_places=2, allow_inf_nan=False)
    increment: Decimal = Field(default=Decimal("0.5"), gt=0, decimal_places=2)

    @model_validator(mode="after")
    def valid_increment(self) -> "Criterion":
        if self.max_points % self.increment:
            raise ValueError("Criterion maximum must be a multiple of its increment")
        return self


class ExpectedAnswer(Contract):
    choice: str | None = None
    value: Decimal | None = Field(default=None, allow_inf_nan=False)
    abs_tol: Decimal = Field(default=Decimal("0"), ge=0, allow_inf_nan=False)
    rel_tol: Decimal = Field(default=Decimal("0"), ge=0, allow_inf_nan=False)


class Question(Contract):
    id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    type: str = Field(pattern=r"^(mcq|numeric|text|math)$")
    prompt: str = Field(default="", max_length=20000)
    reference_answer: str | None = Field(default=None, max_length=20000)
    max_points: Decimal = Field(gt=0, max_digits=8, decimal_places=2, allow_inf_nan=False)
    criteria: list[Criterion] = Field(min_length=1)
    depends_on: list[str] = Field(default_factory=list)
    policy: Policy = Field(default_factory=Policy)
    expected: ExpectedAnswer | None = None
    # Explicit requirements extracted from a source must agree with approved policy.
    source_requirements: dict[str, bool] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_question(self) -> "Question":
        if len({c.id for c in self.criteria}) != len(self.criteria):
            raise ValueError("Duplicate criterion IDs")
        if sum((c.max_points for c in self.criteria), Decimal(0)) != self.max_points:
            raise ValueError("Criterion points must sum to question maximum")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("Duplicate dependencies")
        for name, required in self.source_requirements.items():
            if name not in Policy.model_fields or getattr(self.policy, name) != required:
                raise ValueError(f"Policy conflict: {name}")
        if self.policy.follow_through and not self.depends_on:
            raise ValueError("Follow-through requires a dependency")
        checks = [c.math_check for c in self.criteria if c.math_check]
        if (
            checks
            and self.policy.follow_through
            and not any(i.question_id for c in checks for i in c.inputs)
        ):
            raise ValueError("Follow-through policy requires an explicit carried-input check")
        for check in checks:
            if (
                self.type == "numeric"
                and check.mode == "value"
                and check.answer_label is None
                and check.expected_value is not None
                and self.expected is not None
                and check.expected_value != self.expected.value
            ):
                raise ValueError("Math check conflicts with the numeric expected value")
        if self.type == "numeric" and self.expected is not None:
            from decimal import localcontext

            from backend.app.domain.math_expression import parse

            for check in checks:
                if (
                    check.answer_label is None
                    and check.mode in {"value", "calculation"}
                    and check.expressions
                ):
                    for expression in check.expressions:
                        value = parse(expression).calculate({i.name: i.value for i in check.inputs})
                        with localcontext() as ctx:
                            ctx.prec = 320
                            tolerance = max(
                                self.expected.abs_tol,
                                abs(self.expected.value) * self.expected.rel_tol,
                            )
                            if abs(value - self.expected.value) > tolerance:
                                raise ValueError("Expression conflicts with the numeric reference")
        if checks and self.type not in {"numeric", "math"}:
            raise ValueError("Math checks require a numeric/math question")
        for check in checks:
            for item in check.inputs:
                if item.question_id and (
                    not self.policy.follow_through or item.question_id not in self.depends_on
                ):
                    raise ValueError(
                        "Carried inputs require approved follow-through and a declared dependency"
                    )
        if (
            checks
            and self.policy.show_work
            and not any(c.mode in {"method", "calculation"} for c in checks)
        ):
            raise ValueError("Show-work policy requires a method/calculation check")
        if checks and self.policy.require_units and not any(c.units for c in checks):
            raise ValueError("Units policy requires a check with approved units")
        if self.type == "mcq" and (self.expected is None or not self.expected.choice):
            raise ValueError("MCQ requires an approved expected choice")
        if self.type == "numeric" and (self.expected is None or self.expected.value is None):
            raise ValueError("Numeric question requires an approved expected value")
        return self


class RubricCitation(Contract):
    question_id: str
    page: int = Field(ge=1)
    start: int = Field(ge=0)
    end: int = Field(ge=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError("Rubric citations must contain source text")
        return self


class RubricSource(Contract):
    ai_request_id: UUID | None = None
    gap_resolutions: dict[str, str] = Field(default_factory=dict, max_length=200)
    document_id: UUID
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewed: bool = False
    references: list[RubricCitation] = Field(default_factory=list, max_length=20000)


class Rubric(Contract):
    source: RubricSource | None = None
    schema_version: str = Field(default="1.0", pattern=r"^1\.0$")
    max_points: Decimal = Field(gt=0, max_digits=8, decimal_places=2, allow_inf_nan=False)
    questions: list[Question] = Field(min_length=1)
    unresolved_flags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_rubric(self) -> "Rubric":
        by_id = {q.id: q for q in self.questions}
        if len(by_id) != len(self.questions):
            raise ValueError("Duplicate question IDs")
        if sum((q.max_points for q in self.questions), Decimal(0)) != self.max_points:
            raise ValueError("Question points must sum to rubric maximum")
        remaining = {q.id: set(q.depends_on) for q in self.questions}
        for deps in remaining.values():
            if not deps.issubset(by_id):
                raise ValueError("Unknown question dependency")
        for question in self.questions:
            for criterion in question.criteria:
                for item in criterion.math_check.inputs if criterion.math_check else []:
                    if item.question_id:
                        source = by_id[item.question_id]
                        if source.type not in {"numeric", "math"}:
                            raise ValueError(
                                "Carried inputs require a numeric/math source question"
                            )
                        if (
                            source.type == "numeric"
                            and item.answer_label is None
                            and item.value != source.expected.value
                        ):
                            raise ValueError(
                                "Carried input reference conflicts with the source expected value"
                            )
        # Kahn's algorithm avoids recursion depth failures on large rubric graphs.
        while remaining:
            ready = {key for key, deps in remaining.items() if not deps}
            if not ready:
                raise ValueError("Dependency cycle")
            remaining = {key: deps - ready for key, deps in remaining.items() if key not in ready}
        return self

    def require_approvable(
        self, assignment_max: Decimal, *, uploaded_for_automatic_grading: bool = False
    ) -> None:
        if self.source and not self.source.reviewed and not uploaded_for_automatic_grading:
            raise ValueError("Review the original marking scheme before approval")
        if self.unresolved_flags:
            raise ValueError("Unresolved rubric flags prevent approval")
        if self.max_points != assignment_max:
            raise ValueError("Rubric maximum does not match assignment")


def validate_points(points: Decimal | None, criterion: Criterion, status: AnswerStatus) -> None:
    if status in {AnswerStatus.MISSING, AnswerStatus.AMBIGUOUS, AnswerStatus.ILLEGIBLE}:
        if points is not None:
            raise ValueError("Unresolved answers must retain null marks")
        return
    if points is None:
        return  # Unresolved proposals are permitted; approval must reject them.
    if not points.is_finite() or not Decimal(0) <= points <= criterion.max_points:
        raise ValueError("Score outside criterion bounds")
    if points % criterion.increment:
        raise ValueError("Score violates allowed increment")
    if status == AnswerStatus.BLANK and points != 0:
        raise ValueError("An explicit blank answer cannot receive awarded points")
