"""Typed, data-only local archives. No SQL, credentials, scripts or arbitrary extraction."""

import hashlib
import json
import os
import stat
import zipfile
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import JSON, Boolean, DateTime, Integer, Numeric, String, Uuid, insert, null, select

from backend.app.domain.backups import BackupManifest, FileBackup, TableBackup
from backend.app.models import Base
from backend.app.services.workflow import WorkflowError
from backend.app.storage.local import LocalStorage

MAX_ROW_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 100_100
MAX_ROWS = 1_000_000
CHUNK = 1024 * 1024
ROOT = Path(__file__).resolve().parents[3]


def migration_config():
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "backend/migrations"))
    return config


def schema_head():
    return ScriptDirectory.from_config(migration_config()).get_current_head()


def check_schema(connection):
    if set(MigrationContext.configure(connection).get_current_heads()) != {schema_head()}:
        raise WorkflowError(409, "Migrate the workspace before backing up or restoring")


def private_root(path):
    if path.is_symlink():
        raise WorkflowError(409, "Private backup/recovery directories cannot be symlinks")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    sync_directory(path.parent)
    return path.resolve()


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def encode(value):
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        # SQLite test databases do not return timezone info; application timestamps are UTC.
        return value.replace(tzinfo=value.tzinfo or UTC).astimezone(UTC).isoformat()
    raise TypeError("Unsupported backup value")


def json_bytes(value):
    return json.dumps(
        value, default=encode, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def load_json(data):
    def invalid(_value):
        raise ValueError("Non-finite JSON number")

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    return json.loads(data, parse_constant=invalid, object_pairs_hook=unique_pairs)


def table_records(connection, table):
    json_columns = [c for c in table.columns if isinstance(c.type, JSON)]
    statement = select(
        table, *(c.is_(None).label("__null_" + c.name) for c in json_columns)
    ).order_by(table.c.id)
    for row in connection.execute(statement).mappings():
        yield {
            "values": {c.name: row[c.name] for c in table.columns},
            "sql_nulls": [c.name for c in json_columns if row["__null_" + c.name]],
        }


def entry(name):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    info.compress_type = zipfile.ZIP_STORED
    return info


def key_parts(key, tenant_id=None, course_id=None):
    parts = key.split("/")
    if len(parts) != 3 or any(str(UUID(part)) != part for part in parts):
        raise ValueError("Invalid private storage key")
    if tenant_id is not None and parts[0] != str(tenant_id):
        raise ValueError("File is outside this workspace")
    if course_id is not None and parts[1] != str(course_id):
        raise ValueError("File is outside its course")
    return parts


def assert_snapshot_owner(connection, actor):
    for table in Base.metadata.sorted_tables:
        if connection.scalar(
            select(table.c.id).where(table.c.tenant_id != actor.tenant_id).limit(1)
        ):
            raise WorkflowError(403, "Local backup requires a single-tenant workspace")
    courses = Base.metadata.tables["courses"]
    if connection.scalar(select(courses.c.id).where(courses.c.owner_id != actor.user_id).limit(1)):
        raise WorkflowError(403, "Local backup requires ownership of every course")
    users = Base.metadata.tables["users"]
    if not connection.scalar(
        select(users.c.id).where(users.c.id == actor.user_id, users.c.tenant_id == actor.tenant_id)
    ):
        raise WorkflowError(403, "Local workspace owner is unavailable")


def write_archive(engine, settings, actor, path):
    """Use one DB snapshot; include only immutable blobs referenced by that snapshot."""
    manifest = BackupManifest(
        schema_revision=schema_head(),
        created_at=datetime.now(UTC),
        tenant_id=actor.tenant_id,
        owner_id=actor.user_id,
        tables={},
        files=[],
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    total, row_count = 0, 0
    with engine.connect() as connection:
        if engine.dialect.name == "postgresql":
            connection = connection.execution_options(isolation_level="REPEATABLE READ")
        else:
            connection.exec_driver_sql("BEGIN")
        check_schema(connection)
        assert_snapshot_owner(connection, actor)
        files = list(connection.execute(select(Base.metadata.tables["files"])).mappings())
        if len(files) + len(Base.metadata.tables) + 1 > MAX_ENTRIES:
            raise WorkflowError(413, "Too many records/files for one local backup")
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            for table in Base.metadata.sorted_tables:
                digest, size, rows = hashlib.sha256(), 0, 0
                name = "tables/" + table.name + ".jsonl"
                with archive.open(entry(name), "w", force_zip64=True) as target:
                    for record in table_records(connection, table):
                        line = json_bytes(record) + b"\n"
                        if len(line) > MAX_ROW_BYTES:
                            raise WorkflowError(413, "A workspace row exceeds the backup limit")
                        total += len(line)
                        row_count += 1
                        if total > settings.backup_max_bytes or row_count > MAX_ROWS:
                            raise WorkflowError(
                                413, "Workspace exceeds the configured backup limit"
                            )
                        target.write(line)
                        digest.update(line)
                        size += len(line)
                        rows += 1
                manifest.tables[table.name] = TableBackup(
                    path=name, rows=rows, size_bytes=size, sha256=digest.hexdigest()
                )
            storage = LocalStorage(settings.storage_root, settings.max_upload_bytes)
            for file in files:
                key_parts(file["storage_key"], actor.tenant_id, file["course_id"])
                source = storage._path(actor.tenant_id, file["course_id"], file["storage_key"])
                digest, size = hashlib.sha256(), 0
                with (
                    source.open("rb") as origin,
                    archive.open(
                        entry("files/" + file["storage_key"]), "w", force_zip64=True
                    ) as target,
                ):
                    if not stat.S_ISREG(os.fstat(origin.fileno()).st_mode):
                        raise WorkflowError(409, "A referenced source is not a regular file")
                    for chunk in iter(lambda: origin.read(CHUNK), b""):
                        size += len(chunk)
                        total += len(chunk)
                        if total > settings.backup_max_bytes or size > file["size_bytes"]:
                            raise WorkflowError(413, "Referenced files exceed the backup limits")
                        target.write(chunk)
                        digest.update(chunk)
                if size != file["size_bytes"] or digest.hexdigest() != file["sha256"]:
                    raise WorkflowError(
                        409, "A referenced source is missing or changed; backup was not published"
                    )
                manifest.files.append(
                    FileBackup(
                        storage_key=file["storage_key"], size_bytes=size, sha256=file["sha256"]
                    )
                )
            archive.writestr(entry("manifest.json"), json_bytes(manifest.model_dump(mode="json")))
    with path.open("rb") as durable:
        os.fsync(durable.fileno())
    if path.stat().st_size > settings.backup_max_bytes:
        raise WorkflowError(413, "Backup exceeds the configured archive limit")
    return manifest


def decode_record(table, record):
    if not isinstance(record, dict) or set(record) != {"values", "sql_nulls"}:
        raise ValueError("Invalid backup row")
    values, nulls = record["values"], record["sql_nulls"]
    if (
        not isinstance(values, dict)
        or set(values) != set(table.columns.keys())
        or not isinstance(nulls, list)
    ):
        raise ValueError("Backup columns do not match this app version")
    if len(nulls) != len(set(nulls)) or any(
        n not in table.c or not isinstance(table.c[n].type, JSON) for n in nulls
    ):
        raise ValueError("Invalid SQL-null markers")
    result = {}
    for column in table.columns:
        value, kind = values[column.name], column.type
        if column.name in nulls:
            if value is not None or not column.nullable:
                raise ValueError("Invalid SQL null")
            result[column.name] = null()
            continue
        if isinstance(kind, JSON):
            result[column.name] = JSON.NULL if value is None else value
            continue
        if value is None:
            if not column.nullable:
                raise ValueError("Missing required column")
        elif isinstance(kind, Uuid):
            if not isinstance(value, str) or str(UUID(value)) != value:
                raise ValueError("Invalid UUID")
            value = UUID(value)
        elif isinstance(kind, Numeric):
            if not isinstance(value, str) or len(value) > 60:
                raise ValueError("Invalid decimal")
            value = Decimal(value)
            if not value.is_finite():
                raise ValueError("Invalid decimal")
        elif isinstance(kind, DateTime):
            value = datetime.fromisoformat(value)
            if value.tzinfo is None:
                raise ValueError("Timestamp must include a timezone")
        elif isinstance(kind, Boolean):
            if type(value) is not bool:
                raise ValueError("Invalid boolean")
        elif isinstance(kind, Integer):
            if type(value) is not int or not -(2**31) <= value < 2**31:
                raise ValueError("Invalid integer")
        elif isinstance(kind, String):
            if not isinstance(value, str) or kind.length and len(value) > kind.length:
                raise ValueError("Invalid text")
        else:
            raise ValueError("Unsupported backup column type")
        result[column.name] = value
    return result


def records(archive, table, spec):
    digest, size, count = hashlib.sha256(), 0, 0
    with archive.open(spec.path) as source:
        while line := source.readline(MAX_ROW_BYTES + 1):
            if len(line) > MAX_ROW_BYTES or not line.endswith(b"\n"):
                raise ValueError("Invalid or excessive backup row")
            digest.update(line)
            size += len(line)
            count += 1
            if count > spec.rows or size > spec.size_bytes:
                raise ValueError("Table size/count mismatch")
            raw = load_json(line)
            yield raw, decode_record(table, raw)
    if count != spec.rows or size != spec.size_bytes or digest.hexdigest() != spec.sha256:
        raise ValueError("Table checksum/count mismatch")


def verify_archive(path, settings, actor):
    try:
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > settings.backup_max_bytes
        ):
            raise ValueError("Invalid backup file or size")
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(infos) > MAX_ENTRIES or len(set(names)) != len(names):
                raise ValueError("Duplicate or excessive archive entries")
            if sum(info.file_size for info in infos) > settings.backup_max_bytes:
                raise ValueError("Archive exceeds the expanded size limit")
            for info in infos:
                mode = info.external_attr >> 16
                if (
                    info.compress_type != zipfile.ZIP_STORED
                    or info.flag_bits & 1
                    or stat.S_IFMT(mode) != stat.S_IFREG
                ):
                    raise ValueError("Unsupported archive entry type")
            if (
                "manifest.json" not in names
                or archive.getinfo("manifest.json").file_size > MAX_ROW_BYTES
            ):
                raise ValueError("Missing or excessive manifest")
            manifest = BackupManifest.model_validate(load_json(archive.read("manifest.json")))
            if manifest.schema_revision != schema_head() or set(manifest.tables) != set(
                Base.metadata.tables
            ):
                raise ValueError("Backup requires a different app/schema version")
            if manifest.tenant_id != actor.tenant_id or manifest.owner_id != actor.user_id:
                raise WorkflowError(403, "Backup belongs to a different local workspace owner")
            expected, file_rows, owner_found = {"manifest.json"}, {}, False
            if sum(t.rows for t in manifest.tables.values()) > MAX_ROWS:
                raise ValueError("Too many rows")
            for table in Base.metadata.sorted_tables:
                spec = manifest.tables[table.name]
                if spec.path != "tables/" + table.name + ".jsonl":
                    raise ValueError("Invalid table path")
                expected.add(spec.path)
                seen = set()
                for raw, decoded in records(archive, table, spec):
                    if decoded["tenant_id"] != actor.tenant_id or decoded["id"] in seen:
                        raise ValueError("Cross-tenant or duplicate record")
                    seen.add(decoded["id"])
                    if table.name == "courses" and decoded["owner_id"] != actor.user_id:
                        raise ValueError("Backup includes another owner's course")
                    if table.name == "users" and decoded["id"] == actor.user_id:
                        owner_found = True
                    if table.name == "files":
                        key_parts(decoded["storage_key"], actor.tenant_id, decoded["course_id"])
                        if decoded["storage_key"] in file_rows:
                            raise ValueError("Duplicate storage key")
                        file_rows[decoded["storage_key"]] = raw["values"]
            if not owner_found or len(file_rows) != len(manifest.files):
                raise ValueError("Backup owner/files are incomplete")
            seen = set()
            for file in manifest.files:
                key_parts(file.storage_key, actor.tenant_id)
                row = file_rows.get(file.storage_key)
                if (
                    file.storage_key in seen
                    or row is None
                    or row["size_bytes"] != file.size_bytes
                    or row["sha256"] != file.sha256
                ):
                    raise ValueError("File manifest does not match database rows")
                seen.add(file.storage_key)
                name = "files/" + file.storage_key
                expected.add(name)
                if archive.getinfo(name).file_size != file.size_bytes:
                    raise ValueError("File size mismatch")
                digest = hashlib.sha256()
                with archive.open(name) as source:
                    for chunk in iter(lambda: source.read(CHUNK), b""):
                        digest.update(chunk)
                if digest.hexdigest() != file.sha256:
                    raise ValueError("File checksum mismatch")
            if set(names) != expected:
                raise ValueError("Unexpected or missing archive members")
            return manifest
    except WorkflowError:
        raise
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        zipfile.BadZipFile,
        InvalidOperation,
        OverflowError,
        RecursionError,
    ) as exc:
        raise WorkflowError(
            422, "Backup verification failed: invalid, incomplete, damaged or incompatible archive"
        ) from exc


def restore_archive(engine, storage_root, path, settings, actor):
    """Restore only into an empty migrated database and new directory; never disable guards."""
    manifest = verify_archive(path, settings, actor)
    if storage_root.exists() or storage_root.is_symlink():
        raise WorkflowError(409, "Recovery storage must be a new directory")
    with engine.begin() as connection:
        if engine.dialect.name == "sqlite":
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        check_schema(connection)
        for table in Base.metadata.sorted_tables:
            if connection.scalar(select(table.c.id).limit(1)):
                raise WorkflowError(
                    409,
                    "Restore requires an empty database; current workspaces cannot be overwritten",
                )
        storage_root.mkdir(parents=True, mode=0o700)
        approved = []
        with zipfile.ZipFile(path) as archive:
            for table in Base.metadata.sorted_tables:
                for _raw, row in records(archive, table, manifest.tables[table.name]):
                    if table.name == "rubric_versions" and row["state"] == "APPROVED":
                        approved.append((row["id"], row["approved_by"], row["approved_at"]))
                        row = {**row, "state": "DRAFT", "approved_by": None, "approved_at": None}
                    connection.execute(insert(table).values(**row))
            rubrics = Base.metadata.tables["rubric_versions"]
            for identifier, user, date in approved:
                connection.execute(
                    rubrics.update()
                    .where(rubrics.c.id == identifier)
                    .values(state="APPROVED", approved_by=user, approved_at=date)
                )
            # Exact row/null/decimal/history parity after guarded restoration.
            for table in Base.metadata.sorted_tables:
                digest, count = hashlib.sha256(), 0
                for record in table_records(connection, table):
                    digest.update(json_bytes(record) + b"\n")
                    count += 1
                spec = manifest.tables[table.name]
                if digest.hexdigest() != spec.sha256 or count != spec.rows:
                    raise WorkflowError(422, "Restored records do not match the backup")
            storage = LocalStorage(storage_root, settings.max_upload_bytes)
            for file in manifest.files:
                tenant, course, _ = key_parts(file.storage_key, actor.tenant_id)
                target = storage._path(UUID(tenant), UUID(course), file.storage_key)
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with archive.open("files/" + file.storage_key) as origin:
                    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as destination:
                        for chunk in iter(lambda: origin.read(CHUNK), b""):
                            destination.write(chunk)
                        destination.flush()
                        os.fsync(destination.fileno())
                sync_directory(target.parent)
                sync_directory(target.parent.parent)
            sync_directory(storage_root)
            sync_directory(storage_root.parent)
    return manifest
