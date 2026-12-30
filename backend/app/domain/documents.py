from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.app.domain.requests import Revision
from backend.app.domain.rubric import AnswerStatus, Contract


class SourceRange(Contract):
    page: int = Field(ge=1)
    start: int = Field(ge=0)
    end: int = Field(ge=0)

    @model_validator(mode="after")
    def ordered(self) -> "SourceRange":
        if self.end < self.start:
            raise ValueError("Source range ends before its start")
        return self


class MappedAnswer(Contract):
    question_id: str = Field(min_length=1, max_length=80)
    status: AnswerStatus
    ranges: list[SourceRange] = Field(default_factory=list, max_length=100)
    transcription_ids: list[UUID] = Field(default_factory=list, max_length=100)


class PageReview(Contract):
    page: int = Field(ge=1)
    status: Literal["checked", "needs_review"]


class PreparedPage(Contract):
    document_id: UUID
    page: int = Field(ge=1)
    rotation: Literal[0, 90, 180, 270] = 0


class DocumentPreparation(Contract):
    idempotency_key: str = Field(min_length=1, max_length=100)
    pages: list[PreparedPage] = Field(min_length=1, max_length=100)


def original_bbox(bbox, rotation):
    """Map a displayed prepared-page rectangle back to its original orientation."""
    if bbox is None:
        return None
    x0, y0, x1, y1 = bbox
    return {
        0: [x0, y0, x1, y1],
        90: [y0, 1 - x1, y1, 1 - x0],
        180: [1 - x1, 1 - y1, 1 - x0, 1 - y0],
        270: [1 - y1, x0, 1 - y0, x1],
    }[rotation]


class DocumentConfirmation(Revision):
    confirmed: Literal[True]
    pseudonym: str = Field(min_length=1, max_length=80, pattern=r"\S")
    idempotency_key: str = Field(min_length=1, max_length=120)
    answers: list[MappedAnswer] = Field(min_length=1, max_length=200)
    page_reviews: list[PageReview] = Field(min_length=1, max_length=100)


class PageRegion(Contract):
    page: int = Field(ge=1)
    bbox: tuple[float, float, float, float]

    @model_validator(mode="after")
    def normalized(self):
        x0, y0, x1, y1 = self.bbox
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            raise ValueError("Region must lie within the displayed original page")
        return self


class TranscriptionRequestCreate(PageRegion):
    question_id: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=1, max_length=120)
    spend_cap_usd: Decimal = Field(default=Decimal("0.10"), gt=0, max_digits=12, decimal_places=6)
    allow_live: bool = False
    content_authorized: bool = False


class RecognitionJobCreate(Contract):
    model_profile: Literal["auto", "legacy", "typed-economy", "coding-economy", "handwritten"] = (
        "auto"
    )
    ordered_pages: bool = False
    layout_only: bool = False
    idempotency_key: str = Field(min_length=1, max_length=120)
    spend_cap_usd: Decimal = Field(default=Decimal("0.50"), gt=0, max_digits=12, decimal_places=6)
    allow_live: bool = False
    content_authorized: bool = False


class AnswerRevisionCreate(Contract):
    idempotency_key: str = Field(min_length=1, max_length=60)


class TranscriptionCreate(PageRegion):
    question_id: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=1, max_length=120)
    text: str = Field(default="", max_length=20000)
    status: AnswerStatus
    reviewed: Literal[True]
    ai_request_id: UUID | None = None
    reason: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def valid_text(self):
        if self.status == AnswerStatus.MISSING:
            raise ValueError(
                "A missing answer has no transcription region; mark it missing in the mapping"
            )
        if self.status == AnswerStatus.ANSWERED and not self.text.strip():
            raise ValueError("Answered transcriptions require text")
        if self.status == AnswerStatus.BLANK and self.text.strip():
            raise ValueError("Blank regions cannot contain transcribed text")
        if self.ai_request_id is not None and len(self.reason.strip()) < 3:
            raise ValueError("Record how you verified or corrected the AI transcription")
        return self


class AutomaticExamCreate(RecognitionJobCreate):
    grading_style: Literal["normal", "lenient"] = "normal"
    grading_strategy: Literal[
        "auto", "text_only", "direct_visual", "ocr_assisted_visual", "deterministic"
    ] = "text_only"
    pseudonym: str = Field(min_length=1, max_length=80, pattern=r"\S")


class SourceCorrectionCreate(Contract):
    source_question_id: str | None = Field(default=None, max_length=80)
    source_criterion_ids: list[str] = Field(default_factory=list, max_length=100)
    review_elapsed_ms: int | None = Field(default=None, ge=0, le=86400000)
    expected_revision: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=60)
    question_id: str = Field(min_length=1, max_length=80)
    criterion_ids: list[str] = Field(min_length=1, max_length=100)
    kind: Literal["recognition", "structure"]
    text: str = Field(default="", max_length=12000)
    observed_status: Literal["answered", "blank", "illegible"] = "answered"
    regions: list[PageRegion] = Field(default_factory=list, max_length=20)
    reason: str = Field(min_length=3, max_length=2000)
    spend_cap_usd: Decimal = Field(default=Decimal("0.10"), gt=0, max_digits=12, decimal_places=6)
    allow_live: bool = False
    content_authorized: bool = False

    @model_validator(mode="after")
    def valid_correction(self):
        if self.kind == "structure" and not self.regions:
            raise ValueError("Choose the original answer regions for an association correction")
        if (
            self.kind == "recognition"
            and self.observed_status == "answered"
            and not self.text.strip()
        ):
            raise ValueError("Enter the observed student answer")
        if self.observed_status in {"blank", "illegible"} and self.text.strip():
            raise ValueError("Blank/unreadable answers cannot contain invented text")
        if len(set(self.criterion_ids)) != len(self.criterion_ids):
            raise ValueError("Duplicate criterion IDs")
        return self
