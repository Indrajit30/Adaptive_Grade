from typing import Literal

from pydantic import Field

from backend.app.domain.rubric import Contract


class GradingActionCreate(Contract):
    expected_revision: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=120)
    action: Literal["retry", "cancel"]
