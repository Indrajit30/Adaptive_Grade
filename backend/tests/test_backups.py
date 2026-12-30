import copy
import hashlib
import stat
import zipfile
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import IntegrityError

from backend.app.api.dependencies import Actor, get_actor
from backend.app.config import get_settings
from backend.app.main import app
from backend.app.models import Base, Course, User
from backend.app.services import backup_archive as codec
from backend.app.services import backups, workflow
from backend.app.services.workflow import WorkflowError
from backend.tests.test_workflow import client as client
from backend.tests.test_workflow import ready_workflow


def configure(monkeypatch, tmp_path):
    settings = workflow.get_settings().model_copy(
        update={"backup_root": tmp_path / "backups", "recovery_root": tmp_path / "recovery"}
    )
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    return settings


def actor():
    settings = get_settings()
    return Actor(settings.dev_tenant_id, settings.dev_user_id)


def target_engine(tmp_path):
    url = "sqlite:///" + str(tmp_path / (str(uuid4()) + ".sqlite"))
    config = codec.migration_config()
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    return engine


def create_backup(client, key="backup-create"):
    response = client.post("/api/v1/local-backups", json={"idempotency_key": key})
    assert response.status_code == 201, response.text
    return response.json()


def rewrite(source, target, *, change_manifest=None, change_table=None, extra=None):
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(target, "w") as destination:
        manifest = codec.load_json(original.read("manifest.json"))
        data = {
            i.filename: original.read(i.filename)
            for i in original.infolist()
            if i.filename != "manifest.json"
        }
        if change_table:
            name, edit = change_table
            spec = manifest["tables"][name]
            rows = [codec.load_json(line) for line in data[spec["path"]].splitlines()]
            edit(rows)
            payload = b"".join(codec.json_bytes(row) + b"\n" for row in rows)
            data[spec["path"]] = payload
            spec.update(
                rows=len(rows), size_bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest()
            )
        if change_manifest:
            change_manifest(manifest)
        data["manifest.json"] = codec.json_bytes(manifest)
        for name, content in data.items():
            destination.writestr(codec.entry(name), content)
        if extra:
            destination.writestr(*extra)


def test_full_history_files_permissions_and_guarded_restore(client, session, monkeypatch, tmp_path):
    settings = configure(monkeypatch, tmp_path)
    ready_workflow(client)
    # A non-referenced file and nearby configuration must never enter the archive.
    settings.storage_root.joinpath("orphan-secret").write_text("not referenced")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=synthetic-only-secret")
    backup = create_backup(client)
    assert backup["status"] == "READY" and backup["row_counts"]["grading_attempts"] == 3
    source, _ = backups.backup_path(settings, actor(), UUID(backup["id"]))
    assert stat.S_IMODE(source.stat().st_mode) == 0o600
    assert stat.S_IMODE(source.parent.stat().st_mode) == 0o700
    with zipfile.ZipFile(source) as archive:
        assert all(not n.endswith(".env") and "orphan-secret" not in n for n in archive.namelist())
        assert b"synthetic-only-secret" not in b"".join(archive.read(n) for n in archive.namelist())
    response = client.get(f"/api/v1/local-backups/{backup['id']}/download")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.content == source.read_bytes()
    assert client.post(f"/api/v1/local-backups/{backup['id']}/verify").json()["verified"]
    restored = target_engine(tmp_path)
    try:
        codec.restore_archive(restored, tmp_path / "restored-files", source, settings, actor())
        with session.get_bind().connect() as before, restored.connect() as after:
            for table in Base.metadata.sorted_tables:
                assert [codec.json_bytes(row) for row in codec.table_records(before, table)] == [
                    codec.json_bytes(row) for row in codec.table_records(after, table)
                ]
            for table in ("grading_attempts", "grade_decisions", "audit_events"):
                with pytest.raises(IntegrityError):
                    after.execute(text(f"DELETE FROM {table}"))
                after.rollback()
        for file in codec.verify_archive(source, settings, actor()).files:
            assert (tmp_path / "restored-files" / file.storage_key).read_bytes() == (
                settings.storage_root / file.storage_key
            ).read_bytes()
    finally:
        restored.dispose()


def test_create_import_replay_and_no_current_database_overwrite(
    client, session, monkeypatch, tmp_path
):
    settings = configure(monkeypatch, tmp_path)
    first = create_backup(client)
    assert create_backup(client)["id"] == first["id"]
    path, _ = backups.backup_path(settings, actor(), UUID(first["id"]))
    response = client.post(
        "/api/v1/local-backups/import",
        content=path.read_bytes(),
        headers={"Content-Type": "application/zip", "Idempotency-Key": "import"},
    )
    assert response.status_code == 201, response.text
    replay = client.post(
        "/api/v1/local-backups/import",
        content=path.read_bytes(),
        headers={"Content-Type": "application/zip", "Idempotency-Key": "import"},
    )
    assert replay.json()["id"] == response.json()["id"]
    with pytest.raises(WorkflowError, match="empty database"):
        codec.restore_archive(
            session.get_bind(), tmp_path / "must-not-overwrite", path, settings, actor()
        )
    assert session.scalar(select(func.count()).select_from(Course)) == 1
    assert len(client.get("/api/v1/local-backups").json()["backups"]) == 2


@pytest.mark.parametrize(
    "corruption",
    [
        "extra",
        "traversal",
        "symlink",
        "wrong_schema",
        "missing_file",
        "file_bytes",
        "foreign_tenant",
        "duplicate_id",
        "invalid_decimal",
    ],
)
def test_untrusted_or_damaged_archives_are_rejected(
    client, session, monkeypatch, tmp_path, corruption
):
    from backend.tests.test_workflow import approve, upload

    settings = configure(monkeypatch, tmp_path)
    approve(client)
    upload(client)
    backup = create_backup(client)
    source, _ = backups.backup_path(settings, actor(), UUID(backup["id"]))
    changed = tmp_path / "changed.zip"
    if corruption in {"extra", "traversal", "symlink"}:
        info = codec.entry(
            "unexpected.txt"
            if corruption == "extra"
            else "../../escape"
            if corruption == "traversal"
            else "link"
        )
        if corruption == "symlink":
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
        rewrite(source, changed, extra=(info, b"untrusted"))
    elif corruption == "wrong_schema":
        rewrite(source, changed, change_manifest=lambda m: m.update(schema_revision="unknown"))
    elif corruption in {"missing_file", "file_bytes"}:
        with zipfile.ZipFile(source) as original, zipfile.ZipFile(changed, "w") as destination:
            for info in original.infolist():
                if info.filename.startswith("files/"):
                    if corruption == "missing_file":
                        continue
                    destination.writestr(info, b"x" * info.file_size)
                else:
                    destination.writestr(info, original.read(info.filename))
    elif corruption == "foreign_tenant":
        rewrite(
            source,
            changed,
            change_table=("users", lambda rows: rows[0]["values"].update(tenant_id=str(uuid4()))),
        )
    elif corruption == "duplicate_id":
        rewrite(
            source,
            changed,
            change_table=("users", lambda rows: rows.append(copy.deepcopy(rows[0]))),
        )
    else:
        rewrite(
            source,
            changed,
            change_table=("assignments", lambda rows: rows[0]["values"].update(max_points="NaN")),
        )
    with pytest.raises(WorkflowError) as error:
        codec.verify_archive(changed, settings, actor())
    assert error.value.status in {403, 422}
    assert session.scalar(select(func.count()).select_from(Course)) == 1
    assert not (tmp_path / "escape").exists()


def test_missing_source_and_archive_limits_do_not_publish_a_ready_backup(
    client, session, monkeypatch, tmp_path
):
    from backend.app.models import File
    from backend.tests.test_workflow import approve, upload

    settings = configure(monkeypatch, tmp_path)
    approve(client)
    upload(client)
    file = session.scalar(select(File))
    (settings.storage_root / file.storage_key).unlink()
    response = client.post("/api/v1/local-backups", json={"idempotency_key": "missing"})
    assert response.status_code == 422
    assert not list(settings.backup_root.glob("*/workspace.agbackup.zip"))
    settings = settings.model_copy(update={"backup_max_bytes": 1024})
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    response = client.post(
        "/api/v1/local-backups/import",
        content=b"x" * 1025,
        headers={"Content-Type": "application/zip", "Idempotency-Key": "too-big"},
    )
    assert response.status_code == 413
    assert not list(settings.backup_root.glob(".incoming-*"))


def test_backup_tools_are_local_owner_only_and_reject_mixed_tenants(
    client, session, monkeypatch, tmp_path
):
    configure(monkeypatch, tmp_path)
    stranger = User(tenant_id=actor().tenant_id, display_name="Not the local owner")
    session.add(stranger)
    session.commit()
    app.dependency_overrides[get_actor] = lambda: Actor(stranger.tenant_id, stranger.id)
    assert client.get("/api/v1/local-backups").status_code == 403
    app.dependency_overrides.pop(get_actor)
    session.add(User(tenant_id=uuid4(), display_name="Another tenant"))
    session.commit()
    assert (
        client.post("/api/v1/local-backups", json={"idempotency_key": "mixed"}).status_code == 403
    )


def test_recovery_http_mode_blocks_writes_before_dispatch(client, monkeypatch, tmp_path):
    import backend.app.main as main

    settings = configure(monkeypatch, tmp_path).model_copy(update={"recovery_read_only": True})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    response = client.post("/api/v1/assignments", json={"would": "change data"})
    assert response.status_code == 409 and "read-only" in response.json()["detail"]
    assert client.get("/api/v1/courses").status_code == 200


def test_existing_recovery_directory_is_never_overwritten(client, session, monkeypatch, tmp_path):
    settings = configure(monkeypatch, tmp_path)
    saved = create_backup(client)
    archive, _ = backups.backup_path(settings, actor(), saved["id"])
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "precious").write_text("keep")
    engine = target_engine(tmp_path)
    try:
        with pytest.raises(WorkflowError, match="new directory"):
            codec.restore_archive(engine, existing, archive, settings, actor())
        assert (existing / "precious").read_text() == "keep"
    finally:
        engine.dispose()


def test_invalid_relations_roll_back_the_entire_restore(client, session, monkeypatch, tmp_path):
    settings = configure(monkeypatch, tmp_path)
    saved = create_backup(client)
    source, _ = backups.backup_path(settings, actor(), saved["id"])
    damaged = tmp_path / "invalid-relations.zip"
    rewrite(
        source,
        damaged,
        change_table=("assignments", lambda rows: rows[0]["values"].update(course_id=str(uuid4()))),
    )
    engine = target_engine(tmp_path)
    try:
        with pytest.raises(IntegrityError):
            codec.restore_archive(engine, tmp_path / "partial-copy", damaged, settings, actor())
        with engine.connect() as connection:
            for table in Base.metadata.sorted_tables:
                assert connection.scalar(select(func.count()).select_from(table)) == 0
        assert session.scalar(select(func.count()).select_from(Course)) == 1
    finally:
        engine.dispose()


def test_concurrent_operations_and_missing_restore_confirmation_are_rejected(
    client, monkeypatch, tmp_path
):
    settings = configure(monkeypatch, tmp_path)
    saved = create_backup(client)
    with backups.operation_lock(settings):
        response = client.post("/api/v1/local-backups", json={"idempotency_key": "concurrent"})
        assert response.status_code == 409
    response = client.post(
        f"/api/v1/local-backups/{saved['id']}/restore-copy",
        json={"idempotency_key": "no-confirmation", "confirm_copy": False},
    )
    assert response.status_code == 422
    assert not list(settings.recovery_root.glob("*/meta.json"))


def test_recovery_launch_configuration_forces_offline_and_requires_explicit_edit_mode():
    from pathlib import Path

    from sqlalchemy.engine import URL

    from backend.app.backup_cli import preview_environment
    from backend.app.config import Settings

    identifier = uuid4()
    url = URL.create(
        "postgresql+psycopg",
        username="synthetic",
        password="synthetic-password",
        database="synthetic-copy",
        host="127.0.0.1",
    )
    for editable in (False, True):
        env = preview_environment(url, Path("synthetic-storage"), identifier, editable=editable)
        settings = Settings(_env_file=None, **{k.lower(): v for k, v in env.items()})
        assert not settings.live_api_enabled and not settings.vision_transcription_enabled
        assert settings.recovery_read_only is not editable
        assert settings.grading_worker_enabled is editable
        assert settings.intake_worker_enabled is editable
        assert settings.recovery_copy_id == identifier
        assert "synthetic-password" not in repr(settings)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://user@remote.invalid/data",
        "postgresql+psycopg://user@/data",
        "postgresql+psycopg://user@/data?host=/socket,remote.invalid",
        "postgresql+psycopg://user@127.0.0.1/data?service=other",
        "postgresql+psycopg://user@127.0.0.1/data?hostaddr=192.0.2.1",
    ],
)
def test_recovery_refuses_remote_or_ambiguous_connections_without_connecting(url):
    engine = create_engine(url)
    try:
        with pytest.raises(WorkflowError, match="local PostgreSQL"):
            backups.local_postgres(engine)
    finally:
        engine.dispose()


def test_editable_recovery_copy_keeps_backup_and_sibling_recovery_paths_separate(
    client, monkeypatch, tmp_path
):
    settings = configure(monkeypatch, tmp_path)
    identifier = uuid4()
    copy = settings.model_copy(
        update={
            "recovery_copy_id": identifier,
            "storage_root": settings.recovery_root / str(identifier) / "storage",
        }
    )
    backup, recovery = backups.roots(copy)
    assert backup == settings.backup_root.resolve() and recovery == settings.recovery_root.resolve()
    invalid = copy.model_copy(update={"recovery_copy_id": uuid4()})
    with pytest.raises(WorkflowError, match="separate"):
        backups.roots(invalid)
