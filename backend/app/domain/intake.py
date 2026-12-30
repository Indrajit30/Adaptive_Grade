from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from backend.app.domain.rubric import Contract


class IntakeFile(Contract):
    client_key: UUID
    display_name: str = Field(min_length=1, max_length=200, pattern=r"\S")
    size_bytes: int = Field(gt=0)
    pseudonym: str = Field(default="", max_length=80)

    @field_validator("display_name")
    @classmethod
    def basename_only(cls, value):
        if any(ord(char) < 32 or char in "/\\" for char in value):
            raise ValueError("Use a filename without path separators or control characters")
        return value


class BatchCreate(Contract):
    rubric_version_id: UUID
    idempotency_key: str = Field(min_length=1, max_length=120)
    files: list[IntakeFile] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_keys(self):
        if len({f.client_key for f in self.files}) != len(self.files):
            raise ValueError("Each file needs a unique client key")
        return self


class IntakeActionCreate(Contract):
    expected_revision: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=120)
    action: Literal["retry", "cancel"]
