from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from backend.app.domain.rubric import Contract


class BackupRequest(Contract):
    idempotency_key: str = Field(min_length=1, max_length=120)


class RestoreRequest(BackupRequest):
    confirm_copy: Literal[True]


class TableBackup(Contract):
    path: str
    rows: int = Field(ge=0, le=1_000_000)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class FileBackup(Contract):
    storage_key: str
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class BackupManifest(Contract):
    format: Literal["adaptivegrade-local-backup"] = "adaptivegrade-local-backup"
    version: Literal[1] = 1
    schema_revision: str
    created_at: datetime
    tenant_id: UUID
    owner_id: UUID
    tables: dict[str, TableBackup]
    files: list[FileBackup]
