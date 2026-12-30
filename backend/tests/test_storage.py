import stat
from uuid import uuid4

import pytest

from backend.app.storage.local import LocalStorage


def test_storage_is_private_and_scoped(tmp_path):
    storage = LocalStorage(tmp_path / "private", 100)
    tenant, course = uuid4(), uuid4()
    saved = storage.put(tenant, course, b"synthetic answer")
    assert storage.read(tenant, course, saved.key) == b"synthetic answer"
    assert saved.size_bytes == 16
    assert stat.S_IMODE((storage.root / saved.key).stat().st_mode) == 0o600
    with pytest.raises(ValueError, match="scope"):
        storage.read(uuid4(), course, saved.key)
    with pytest.raises(ValueError, match="scope"):
        storage.read(tenant, uuid4(), saved.key)
    with pytest.raises(ValueError):
        storage.read(tenant, course, f"{tenant}/{course}/../../secret")
    with pytest.raises(ValueError, match="size"):
        storage.put(tenant, course, b"x" * 101)


def test_storage_rejects_symlink(tmp_path):
    storage = LocalStorage(tmp_path / "private", 100)
    tenant, course = uuid4(), uuid4()
    external = tmp_path / "outside"
    external.mkdir()
    (storage.root / str(tenant)).symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="Symlinks"):
        storage.put(tenant, course, b"hello")
