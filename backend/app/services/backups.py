"""Private backup catalog and isolated recovery copies. Never replace a live database."""

import fcntl
import hashlib
import json
import os
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from alembic import command
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from backend.app.api.dependencies import Actor
from backend.app.models import Course, User
from backend.app.services import backup_archive as codec
from backend.app.services.workflow import WorkflowError


def configured_owner(settings, actor):
    if (
        settings.app_env not in {"development", "test"}
        or not settings.dev_auth_enabled
        or actor != Actor(settings.dev_tenant_id, settings.dev_user_id)
    ):
        raise WorkflowError(
            403, "Local backup tools are available to the configured workspace owner only"
        )


def authorize(session, settings, actor):
    configured_owner(settings, actor)
    if settings.recovery_read_only:
        raise WorkflowError(
            409, "Recovery copies are read-only; use the original workspace for backup tools"
        )
    if (
        session.scalar(
            select(User.id).where(User.id == actor.user_id, User.tenant_id == actor.tenant_id)
        )
        is None
    ):
        raise WorkflowError(403, "Local workspace owner is unavailable")
    if session.scalar(
        select(Course.id)
        .where(Course.tenant_id == actor.tenant_id, Course.owner_id != actor.user_id)
        .limit(1)
    ):
        raise WorkflowError(403, "Local backup tools require ownership of every course")
    # Reject mixed-tenant copies even when the other tenant has no course.
    for table in codec.Base.metadata.sorted_tables:
        if session.scalar(select(table.c.id).where(table.c.tenant_id != actor.tenant_id).limit(1)):
            raise WorkflowError(403, "Local backup tools require a single-tenant workspace")


def roots(settings):
    backup = codec.private_root(settings.backup_root)
    recovery = codec.private_root(settings.recovery_root)
    source = settings.storage_root.resolve()

    def overlap(a, b):
        return a == b or a.is_relative_to(b) or b.is_relative_to(a)

    inspected_source = (
        settings.recovery_copy_id is not None
        and source == (recovery / str(settings.recovery_copy_id) / "storage").resolve()
    )
    if (
        overlap(backup, recovery)
        or overlap(backup, source)
        or (overlap(recovery, source) and not inspected_source)
    ):
        raise WorkflowError(409, "Backup, recovery and active storage directories must be separate")
    return backup, recovery


@contextmanager
def operation_lock(settings):
    backup, _ = roots(settings)
    fd = os.open(backup / ".operation.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorkflowError(
                409, "Another backup or restore is running; refresh and retry"
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def operation_id(actor, operation, key):
    if not key or len(key) > 120:
        raise WorkflowError(422, "Use an idempotency key of 1–120 characters")
    return uuid5(
        NAMESPACE_URL, f"adaptivegrade:{actor.tenant_id}:{actor.user_id}:{operation}:{key}"
    )


def write_meta(folder, data):
    temporary = folder / (".meta-" + str(uuid4()))
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as target:
        json.dump(data, target, sort_keys=True)
        target.flush()
        os.fsync(target.fileno())
    os.replace(temporary, folder / "meta.json")
    codec.sync_directory(folder)
    codec.sync_directory(folder.parent)


def read_meta(folder, actor, *, ready=True):
    if folder.is_symlink() or not folder.is_dir() or (folder / "meta.json").is_symlink():
        raise WorkflowError(404, "Saved backup or recovery copy is unavailable")
    try:
        path = folder / "meta.json"
        if path.stat().st_size > 64 * 1024:
            raise ValueError("Excessive metadata")
        data = codec.load_json(path.read_bytes())
        if data["tenant_id"] != str(actor.tenant_id) or data["owner_id"] != str(actor.user_id):
            raise WorkflowError(404, "Saved backup or recovery copy is unavailable")
        if str(UUID(data["id"])) != folder.name:
            raise ValueError("Invalid catalog identity")
        if ready and data["status"] != "READY":
            raise WorkflowError(409, "This operation did not finish; use a new request")
        return data
    except (ValueError, KeyError, OSError, TypeError) as exc:
        raise WorkflowError(404, "Saved backup or recovery copy is unavailable") from exc


def digest_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(codec.CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def summary(manifest):
    return {
        "schema_revision": manifest.schema_revision,
        "snapshot_at": manifest.created_at.isoformat(),
        "row_counts": {name: table.rows for name, table in manifest.tables.items()},
        "file_count": len(manifest.files),
        "file_bytes": sum(f.size_bytes for f in manifest.files),
    }


def public_meta(data):
    return {
        k: v
        for k, v in data.items()
        if k not in {"tenant_id", "owner_id", "request_hash", "connection"}
    }


def base_meta(identifier, actor, kind):
    return {
        "id": str(identifier),
        "tenant_id": str(actor.tenant_id),
        "owner_id": str(actor.user_id),
        "created_at": datetime.now(UTC).isoformat(),
        "kind": kind,
        "status": "PREPARING",
    }


def backup_path(settings, actor, identifier):
    backup, _ = roots(settings)
    folder = backup / str(UUID(str(identifier)))
    data = read_meta(folder, actor)
    path = folder / "workspace.agbackup.zip"
    if path.is_symlink() or not path.is_file() or path.stat().st_size != data["size_bytes"]:
        raise WorkflowError(422, "Saved archive is missing or changed")
    return path, data


def create(engine, settings, actor, key):
    identifier = operation_id(actor, "create", key)
    with operation_lock(settings):
        backup, _ = roots(settings)
        folder = backup / str(identifier)
        if folder.exists():
            return public_meta(read_meta(folder, actor))
        folder.mkdir(mode=0o700)
        data = base_meta(identifier, actor, "created")
        write_meta(folder, data)
        try:
            temporary = folder / "workspace.partial"
            manifest = codec.write_archive(engine, settings, actor, temporary)
            codec.verify_archive(temporary, settings, actor)
            # Recheck current access after the snapshot/copy, before exposing any archive.
            with Session(engine) as session:
                authorize(session, settings, actor)
            data.update(
                summary(manifest),
                status="READY",
                size_bytes=temporary.stat().st_size,
                sha256=digest_file(temporary),
            )
            os.replace(temporary, folder / "workspace.agbackup.zip")
            write_meta(folder, data)
            return public_meta(data)
        except Exception as exc:
            for name in ("workspace.partial", "workspace.agbackup.zip"):
                (folder / name).unlink(missing_ok=True)
            data["status"] = "FAILED"
            write_meta(folder, data)
            if isinstance(exc, WorkflowError):
                raise
            raise WorkflowError(
                422, "Backup could not finish; check source files, disk space and local permissions"
            ) from exc


def import_archive(engine, settings, actor, incoming, key):
    identifier = operation_id(actor, "import", key)
    with operation_lock(settings):
        manifest = codec.verify_archive(incoming, settings, actor)
        checksum = digest_file(incoming)
        backup, _ = roots(settings)
        folder = backup / str(identifier)
        if folder.exists():
            old = read_meta(folder, actor)
            if old["sha256"] != checksum:
                raise WorkflowError(409, "Import key was used for a different archive")
            return public_meta(old)
        with Session(engine) as session:
            authorize(session, settings, actor)
        folder.mkdir(mode=0o700)
        data = base_meta(identifier, actor, "imported")
        data.update(
            summary(manifest), status="READY", size_bytes=incoming.stat().st_size, sha256=checksum
        )
        os.replace(incoming, folder / "workspace.agbackup.zip")
        write_meta(folder, data)
        return public_meta(data)


def list_saved(settings, actor, *, copies=False):
    backup, recovery = roots(settings)
    rows = []
    for folder in (recovery if copies else backup).iterdir():
        try:
            if str(UUID(folder.name)) != folder.name:
                continue
            data = read_meta(folder, actor, ready=False)
            rows.append(public_meta(data))
        except (ValueError, WorkflowError):
            continue
    return sorted(rows, key=lambda d: d["created_at"], reverse=True)[:50]


def verify(settings, actor, identifier):
    with operation_lock(settings):
        path, data = backup_path(settings, actor, identifier)
        if digest_file(path) != data["sha256"]:
            raise WorkflowError(422, "Saved archive checksum does not match")
        manifest = codec.verify_archive(path, settings, actor)
        return {"verified": True, **public_meta(data), **summary(manifest)}


def recovery_database_name(identifier):
    return "ag_recovery_" + UUID(str(identifier)).hex


def local_postgres(engine):
    if engine.dialect.name != "postgresql" or engine.url.host not in {
        None,
        "",
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise WorkflowError(409, "Recovery copy creation requires local PostgreSQL")
    host = engine.url.query.get("host", "")
    port = engine.url.query.get("port", "")
    if not isinstance(host, str) or not isinstance(port, str):
        raise WorkflowError(409, "Recovery copies require one local PostgreSQL connection")
    if not engine.url.host and not host:
        raise WorkflowError(409, "Recovery copies require an explicit local PostgreSQL host")
    if set(engine.url.query) & {"hostaddr", "service", "servicefile"} or "," in host or "," in port:
        raise WorkflowError(409, "Recovery copies require one explicit local PostgreSQL connection")
    if host and not host.startswith("/") and host not in {"localhost", "127.0.0.1", "::1"}:
        raise WorkflowError(409, "Recovery copy creation requires local PostgreSQL")


def create_database(source, name):
    local_postgres(source)
    if not re.fullmatch(r"ag_recovery_[a-f0-9]{32}", name) or name == source.url.database:
        raise WorkflowError(409, "Invalid recovery database")
    admin = create_engine(source.url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            quoted = connection.dialect.identifier_preparer.quote(name)
            connection.execute(text(f"CREATE DATABASE {quoted} TEMPLATE template0"))
    finally:
        admin.dispose()
    return create_engine(source.url.set(database=name), pool_pre_ping=True)


def drop_failed_database(source, name):
    # Only called for a generated database that this operation successfully created.
    if not re.fullmatch(r"ag_recovery_[a-f0-9]{32}", name) or name == source.url.database:
        raise ValueError("Invalid recovery cleanup target")
    admin = create_engine(source.url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            quoted = connection.dialect.identifier_preparer.quote(name)
            connection.execute(text(f"DROP DATABASE {quoted}"))
    finally:
        admin.dispose()


def restore_copy(engine, settings, actor, backup_id, key):
    identifier = operation_id(actor, "restore:" + str(backup_id), key)
    with operation_lock(settings):
        _, recovery = roots(settings)
        folder = recovery / str(identifier)
        if folder.exists():
            return public_meta(read_meta(folder, actor))
        path, backup = backup_path(settings, actor, backup_id)
        if digest_file(path) != backup["sha256"]:
            raise WorkflowError(422, "Saved archive checksum does not match")
        codec.verify_archive(path, settings, actor)
        with Session(engine) as session:
            authorize(session, settings, actor)
        local_postgres(engine)
        folder.mkdir(mode=0o700)
        data = base_meta(identifier, actor, "recovery_copy")
        data.update(backup_id=str(backup_id), database_name=recovery_database_name(identifier))
        data["connection"] = {
            "drivername": engine.url.drivername,
            "username": engine.url.username,
            "host": engine.url.host,
            "port": engine.url.port,
            "query": {k: v for k, v in engine.url.query.items() if k in {"host", "port"}},
            "uses_password": engine.url.password is not None,
        }
        write_meta(folder, data)
        target, database_created = None, False
        try:
            target = create_database(engine, data["database_name"])
            database_created = True
            config = codec.migration_config()
            config.attributes["database_url"] = target.url.render_as_string(hide_password=False)
            command.upgrade(config, "head")
            manifest = codec.restore_archive(target, folder / "storage", path, settings, actor)
            data.update(
                summary(manifest),
                status="READY",
                read_only=True,
                preview_command="make recovery-serve COPY=" + str(identifier),
            )
            write_meta(folder, data)
            return public_meta(data)
        except Exception as exc:
            if target is not None:
                target.dispose()
            if database_created:
                try:
                    drop_failed_database(engine, data["database_name"])
                except Exception:
                    pass  # No force-drop or termination; failed copy remains quarantined.
            data["status"] = "FAILED"
            write_meta(folder, data)
            if isinstance(exc, WorkflowError):
                raise
            raise WorkflowError(
                422,
                "Recovery copy could not be completed; current workspace is unchanged. "
                "Check local PostgreSQL creation permissions and disk space",
            ) from exc
        finally:
            if target is not None:
                target.dispose()


def recovery_target(engine, settings, actor, identifier):
    _, root = roots(settings)
    folder = root / str(UUID(str(identifier)))
    data = read_meta(folder, actor)
    if (
        data.get("database_name") != recovery_database_name(identifier)
        or data.get("read_only") is not True
    ):
        raise WorkflowError(409, "Recovery copy metadata is invalid")
    local_postgres(engine)
    storage = folder / "storage"
    if storage.is_symlink() or not storage.is_dir():
        raise WorkflowError(409, "Recovery files are unavailable")
    from sqlalchemy.engine import URL

    spec = data["connection"]
    if set(spec) != {"drivername", "username", "host", "port", "query", "uses_password"} or set(
        spec["query"]
    ) - {"host", "port"}:
        raise WorkflowError(409, "Invalid recovery connection metadata")
    url = URL.create(
        spec["drivername"],
        username=spec["username"],
        password=engine.url.password if spec["uses_password"] else None,
        host=spec["host"],
        port=spec["port"],
        database=data["database_name"],
        query=spec["query"],
    )
    probe = create_engine(url)
    try:
        local_postgres(probe)
    finally:
        probe.dispose()
    return url, storage.resolve()
