"""Private local adapter. Callers authorize course access before using this adapter."""

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4


@dataclass(frozen=True)
class StoredFile:
    key: str
    sha256: str
    size_bytes: int


class Storage(Protocol):
    def put(self, tenant_id: UUID, course_id: UUID, content: bytes) -> StoredFile: ...
    def read(self, tenant_id: UUID, course_id: UUID, key: str) -> bytes: ...


class LocalStorage:
    def __init__(self, root: Path, max_bytes: int):
        self.root = root.resolve()
        self.max_bytes = max_bytes
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)

    def _path(self, tenant_id: UUID, course_id: UUID, key: str) -> Path:
        parts = key.split("/")
        if len(parts) != 3 or parts[:2] != [str(tenant_id), str(course_id)]:
            raise ValueError("Storage key is outside authorized scope")
        try:
            if str(UUID(parts[2])) != parts[2]:
                raise ValueError("Invalid file identifier")
        except ValueError as exc:
            raise ValueError("Invalid file identifier") from exc
        candidate = self.root.joinpath(*parts)
        # Generated path components only; reject symlinks even within the root.
        if any(
            path.is_symlink() for path in [candidate, candidate.parent, candidate.parent.parent]
        ):
            raise ValueError("Symlinks are not allowed in private storage")
        if not candidate.resolve().is_relative_to(self.root):
            raise ValueError("Storage path escapes root")
        return candidate

    def put(self, tenant_id: UUID, course_id: UUID, content: bytes) -> StoredFile:
        if len(content) > self.max_bytes:
            raise ValueError("Upload exceeds size limit")
        key = f"{tenant_id}/{course_id}/{uuid4()}"
        path = self._path(tenant_id, course_id, key)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.parent.chmod(0o700)
        path.parent.chmod(0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        return StoredFile(key, hashlib.sha256(content).hexdigest(), len(content))

    def read(self, tenant_id: UUID, course_id: UUID, key: str) -> bytes:
        return self._path(tenant_id, course_id, key).read_bytes()
