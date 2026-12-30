"""Explicit instructor-authored Python test cases, never executable test source."""

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.app.domain.rubric import Contract


class CodeAnswer(Contract):
    question_id: str = Field(min_length=1, max_length=80)
    code: str = Field(max_length=20000)


class CodeTest(Contract):
    stdin: str = Field(default="", max_length=8000)
    expected_stdout: str = Field(max_length=16000)


class CodeCriterionTests(Contract):
    question_id: str = Field(min_length=1, max_length=80)
    criterion_id: str = Field(min_length=1, max_length=80)
    cases: list[CodeTest] = Field(min_length=1, max_length=10)


class CodingPaperCreate(Contract):
    language: Literal["python"] = "python"
    rubric_version_id: UUID
    answers: list[CodeAnswer] = Field(min_length=1, max_length=40)
    tests: list[CodeCriterionTests] = Field(default_factory=list, max_length=40)
    tests_authorized: bool = False
    pseudonym: str = Field(min_length=1, max_length=80, pattern=r"\S")
    idempotency_key: str = Field(min_length=1, max_length=90)
    grading_style: Literal["normal", "lenient"] = "normal"
    spend_cap_usd: Decimal = Field(default=Decimal("0.5"), gt=0, decimal_places=6)
    allow_live: Literal[True]
    content_authorized: Literal[True]

    @model_validator(mode="after")
    def bounded(self):
        if len({a.question_id for a in self.answers}) != len(self.answers):
            raise ValueError("Supply one source file per question")
        if len({(t.question_id, t.criterion_id) for t in self.tests}) != len(self.tests):
            raise ValueError("Supply one test group per criterion")
        if self.tests and not self.tests_authorized:
            raise ValueError("Authorize the explicit test-to-marks mapping")
        if sum(len(a.code.encode("utf-8")) for a in self.answers) > 200000:
            raise ValueError("Combined source exceeds 200 KB")
        if sum(len(t.cases) for t in self.tests) > 20:
            raise ValueError("Use at most 20 test cases per paper")
        if any("\x00" in a.code for a in self.answers):
            raise ValueError("Source files must be UTF-8 text without NUL bytes")
        return self
