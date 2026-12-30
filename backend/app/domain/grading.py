from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from backend.app.domain.rubric import AnswerStatus, Contract, Question, validate_points


class Evidence(Contract):
    source_image_id: str | None = None
    image_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    quote_verified: bool | None = None
    file_id: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page: int = Field(ge=1)
    bbox: tuple[float, float, float, float] | None = None
    excerpt: str | None = None
    text_start: int | None = Field(default=None, ge=0)
    text_end: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def valid_box(self) -> "Evidence":
        if (self.text_start is None) != (self.text_end is None):
            raise ValueError("Both source offsets are required")
        if self.text_start is not None and self.text_end < self.text_start:
            raise ValueError("Source offsets are reversed")
        if self.bbox is not None:
            x0, y0, x1, y1 = self.bbox
            if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
                raise ValueError("Region must lie in original normalized page coordinates")
        return self


class CriterionAssessment(Contract):
    manual_override: bool = False
    subquestion_id: str | None = None
    observed_status: AnswerStatus = AnswerStatus.AMBIGUOUS
    observed_answer: str | None = Field(default=None, max_length=4000)
    observed_working: list[str] = Field(default_factory=list, max_length=30)
    alternative_readings: list[str] = Field(default_factory=list, max_length=12)
    inferred_interpretation: str | None = Field(default=None, max_length=2000)
    expected_answer: str | None = None
    recognition: Literal["resolved", "uncertain", "not_assessed"] = "not_assessed"
    structure: Literal["resolved", "uncertain", "not_assessed"] = "not_assessed"
    grading: Literal["resolved", "uncertain", "policy_gap", "not_assessed"] = "not_assessed"
    requires_review: bool = True
    flags: list[str] = Field(default_factory=list)


class CriterionScore(Contract):
    assessment: CriterionAssessment | None = None
    id: str
    points: Decimal | None = Field(default=None, allow_inf_nan=False, decimal_places=2)
    evidence: list[Evidence] = Field(default_factory=list)
    reason: str = Field(min_length=1)


class VerificationInput(Contract):
    name: str
    value: str
    question_id: str | None = None
    evidence: list[Evidence] = Field(default_factory=list)


class MathVerification(Contract):
    criterion_id: str
    mode: Literal["value", "method", "calculation"]
    outcome: Literal["pass", "fail", "review"]
    observed: str | None = None
    expected: str | None = None
    expression: str | None = None
    reason: str
    route: Literal["reference", "follow_through"] = "reference"
    inputs: list[VerificationInput] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)


class GradeResult(Contract):
    coding_provenance: dict | None = None
    grading_strategy: str = "text_only"
    visual_provenance: dict | None = None
    math_verification: list[MathVerification] = Field(default_factory=list)
    provider_proposal: list[CriterionScore] | None = None
    schema_version: str = Field(default="1.0", pattern=r"^1\.0$")
    question_id: str
    answer_status: AnswerStatus
    criteria: list[CriterionScore] = Field(min_length=1)
    flags: list[str] = Field(default_factory=list)

    def validate_against(self, question: Question, allowed_files: dict[str, str]) -> None:
        if self.question_id != question.id:
            raise ValueError("Unknown question")
        scores = {score.id: score for score in self.criteria}
        if len(scores) != len(self.criteria) or set(scores) != {c.id for c in question.criteria}:
            raise ValueError("Exact unique criterion IDs are required")
        if self.provider_proposal is not None:
            original = {score.id: score for score in self.provider_proposal}
            if len(original) != len(self.provider_proposal) or set(original) != set(scores):
                raise ValueError("Original proposal requires exact criterion IDs")
            for criterion in question.criteria:
                score = original[criterion.id]
                validate_points(score.points, criterion, self.answer_status)
                if score.points is not None and score.points > 0 and not score.evidence:
                    raise ValueError("Original proposed marks require evidence")
                for evidence in score.evidence:
                    if allowed_files.get(evidence.file_id) != evidence.sha256:
                        raise ValueError("Original evidence must reference this submission's files")
        if len({r.criterion_id for r in self.math_verification}) != len(self.math_verification):
            raise ValueError("Duplicate math verification criteria")
        for report in self.math_verification:
            if report.criterion_id not in scores:
                raise ValueError("Unknown math verification criterion")
            for evidence in [
                *report.evidence,
                *(e for item in report.inputs for e in item.evidence),
            ]:
                if allowed_files.get(evidence.file_id) != evidence.sha256:
                    raise ValueError("Verification evidence must reference this submission's files")
        for criterion in question.criteria:
            score = scores[criterion.id]
            status = (
                (
                    AnswerStatus.ANSWERED
                    if score.assessment.manual_override
                    else score.assessment.observed_status
                )
                if score.assessment
                else self.answer_status
            )
            validate_points(score.points, criterion, status)
            if (
                score.assessment
                and not score.assessment.manual_override
                and score.points is not None
                and (
                    score.assessment.recognition != "resolved"
                    or score.assessment.structure != "resolved"
                    or score.assessment.grading != "resolved"
                )
            ):
                raise ValueError("Uncertain criteria must retain null marks")
            if score.points is not None and score.points > 0 and not score.evidence:
                raise ValueError("Awarded marks require source evidence")
            for evidence in score.evidence:
                if allowed_files.get(evidence.file_id) != evidence.sha256:
                    raise ValueError("Evidence must reference this submission's files")


def criterion_status(score):
    assessment = score.get("assessment") or {}
    if assessment.get("manual_override"):
        return "human_resolved"
    if score.get("points") is not None:
        return "blank" if assessment.get("observed_status") == "blank" else "graded"
    if score.get("reason") in {
        "VISUAL_CONTEXT_LIMIT",
        "VISUAL_INPUT_UNAVAILABLE",
        "VISUAL_RENDER_FAILED",
        "BUDGET_LIMIT",
        "LIVE_API_DISABLED",
        "PRICING_UNAVAILABLE",
        "PROVIDER_INPUT_LIMIT",
        "PROVIDER_USAGE_UNCERTAIN",
        "PROVIDER_REQUEST_PENDING",
    }:
        return "unprocessed"
    if assessment.get("recognition") == "uncertain":
        return (
            "unreadable"
            if assessment.get("observed_status") == "illegible"
            else "recognition_uncertain"
        )
    if assessment.get("structure") == "uncertain":
        return "structure_uncertain"
    if assessment.get("grading") == "policy_gap":
        return "policy_gap"
    if assessment.get("grading") == "uncertain":
        return "grading_uncertain"
    return "unprocessed"
