"""Recognition plans are independent of answer keys, scores and inference vendors."""

from typing import Literal

from pydantic import Field, model_validator

from backend.app.domain.documents import PageRegion
from backend.app.domain.rubric import Contract


class RecognitionRegion(PageRegion):
    id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")
    question_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")
    part: str | None = Field(default=None, max_length=80)
    answer_type: Literal["mcq", "numeric", "math", "written", "mixed"] = "mixed"


class RecognitionPlan(Contract):
    schema_version: Literal["1.0"] = "1.0"
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_page_count: int | None = Field(default=None, ge=1, le=100)
    regions: list[RecognitionRegion] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_regions(self):
        if len({r.id for r in self.regions}) != len(self.regions):
            raise ValueError("Region IDs must be unique")
        return self


class RecognitionOutcome(Contract):
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    region: RecognitionRegion
    status: Literal["not_run", "answered", "blank", "ambiguous", "illegible", "crossed_out"]
    raw_transcription: str | None = Field(default=None, max_length=20000)
    provider: str | None = None
    model: str | None = None
    request_id: str | None = None
    source_crop_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    uncertainties: list[dict[str, str]] = Field(default_factory=list, max_length=100)
    notes: str = Field(default="", max_length=2000)
    flags: list[str] = Field(default_factory=list)
    human_review_required: Literal[True] = True
