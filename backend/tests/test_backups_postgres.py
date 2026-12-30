import os
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import JSON, create_engine, func, null, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.config import get_settings
from backend.app.db import get_session
from backend.app.main import app
from backend.app.models import Base, File, ProviderCall, Run
from backend.app.providers.pricing import load_price
from backend.app.seed import ASSIGNMENT_ID, COURSE_ID, RUBRIC_ID, seed
from backend.app.services import backup_archive as codec
from backend.app.services import backups, budget, workflow
from backend.app.storage.local import LocalStorage
from backend.tests.test_workflow import ready_workflow

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="Disposable PostgreSQL not configured"
)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    admin = create_engine(os.environ["TEST_DATABASE_URL"])
    name = backups.recovery_database_name(uuid4())
    engine = backups.create_database(admin, name)
    settings = get_settings().model_copy(
        update={
            "storage_root": tmp_path / "source-files",
            "backup_root": tmp_path / "backups",
            "recovery_root": tmp_path / "recovery",
        }
    )
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)
    config = codec.migration_config()
    config.attributes["database_url"] = engine.url.render_as_string(hide_password=False)
    command.upgrade(config, "head")
    with Session(engine) as session:
        seed(session)
    try:
        yield engine, settings, Actor(settings.dev_tenant_id, settings.dev_user_id)
    finally:
        engine.dispose()
        backups.drop_failed_database(admin, name)
        admin.dispose()


def test_postgres_restore_history_billing_nulls_and_readonly_inspection(workspace):
    source, settings, actor = workspace
    recovery_name = None
    with Session(source) as session:
        app.dependency_overrides[get_session] = lambda: session
        try:
            with TestClient(app) as client:
                ready_workflow(client)
        finally:
            app.dependency_overrides.clear()
        run = Run(
            tenant_id=actor.tenant_id,
            assignment_id=ASSIGNMENT_ID,
            rubric_version_id=RUBRIC_ID,
            idempotency_key=str(uuid4()),
            spend_cap_usd=Decimal("1"),
            provider="openai",
            status="GRADING",
        )
        session.add(run)
        session.commit()
        run_id = run.id
    reservation = budget.reserve(
        source,
        tenant_id=actor.tenant_id,
        run_id=run_id,
        run_cap=Decimal("1"),
        monthly_cap=Decimal("25"),
        amount=Decimal("0.012345"),
        model="gpt-6.2-sol",
        prompt_version="backup-test",
        input_hash="a" * 64,
        pricing=load_price("gpt-6.2-sol").snapshot,
    )
    with source.begin() as connection:
        # Preserve both SQL NULL and JSON null distinctly without changing the reserved charge.
        connection.execute(
            ProviderCall.__table__.update()
            .where(ProviderCall.id == reservation)
            .values(
                result=null(), usage=JSON.NULL, status="UNCERTAIN", finished_at=datetime.now(UTC)
            )
        )
    saved = backups.create(source, settings, actor, "native-backup")
    archive, _ = backups.backup_path(settings, actor, saved["id"])
    try:
        copy = backups.restore_copy(source, settings, actor, saved["id"], "native-restore")
        recovery_name = copy["database_name"]
        assert copy["read_only"] and "connection" not in copy
        assert (
            backups.restore_copy(source, settings, actor, saved["id"], "native-restore")["id"]
            == copy["id"]
        )
        # Connection metadata can find a Unix-socket copy even if the original DB is unavailable.
        unrelated = create_engine("postgresql+psycopg://unused@127.0.0.1:9/unavailable")
        try:
            url, storage = backups.recovery_target(unrelated, settings, actor, copy["id"])
        finally:
            unrelated.dispose()
        restored = create_engine(url)
        readonly = create_engine(
            url, connect_args={"options": "-c default_transaction_read_only=on"}
        )
        try:
            with source.connect() as before, restored.connect() as after:
                for table in Base.metadata.sorted_tables:
                    assert [codec.json_bytes(r) for r in codec.table_records(before, table)] == [
                        codec.json_bytes(r) for r in codec.table_records(after, table)
                    ]
                assert after.scalar(select(ProviderCall.reserved_usd)) == Decimal("0.012345")
                assert after.scalar(select(ProviderCall.status)) == "UNCERTAIN"
                with pytest.raises(IntegrityError):
                    after.execute(text("DELETE FROM grade_decisions"))
                after.rollback()
            for file in codec.verify_archive(archive, settings, actor).files:
                assert (storage / file.storage_key).read_bytes() == (
                    settings.storage_root / file.storage_key
                ).read_bytes()
            with readonly.connect() as connection:
                assert connection.scalar(text("SHOW default_transaction_read_only")) == "on"
                with pytest.raises(DBAPIError):
                    connection.execute(text("UPDATE users SET display_name='blocked'"))
                connection.rollback()
        finally:
            restored.dispose()
            readonly.dispose()
    finally:
        if recovery_name:
            backups.drop_failed_database(source, recovery_name)


def test_online_snapshot_excludes_files_committed_after_snapshot(workspace, monkeypatch):
    engine, settings, actor = workspace
    original = codec.table_records
    inserted = False

    def concurrent_write(connection, table):
        nonlocal inserted
        yield from original(connection, table)
        if not inserted:
            inserted = True
            content = b"synthetic concurrent upload"
            stored = LocalStorage(settings.storage_root, settings.max_upload_bytes).put(
                actor.tenant_id, COURSE_ID, content
            )
            with Session(engine) as other:
                other.add(
                    File(
                        tenant_id=actor.tenant_id,
                        course_id=COURSE_ID,
                        storage_key=stored.key,
                        sha256=stored.sha256,
                        size_bytes=stored.size_bytes,
                        mime="text/plain",
                    )
                )
                other.commit()

    monkeypatch.setattr(codec, "table_records", concurrent_write)
    saved = backups.create(engine, settings, actor, "concurrent-backup")
    assert saved["file_count"] == 0 and saved["row_counts"]["files"] == 0
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(File)) == 1
