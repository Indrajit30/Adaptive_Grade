# Local backup and recovery

Open **Backups & recovery** in the sidebar. This backs up the whole local workspace, including its courses, rubrics, confirmed submissions, proposed/approved marks, audit history, cost reservations, uploaded sources, transcription crops and saved jobs. Only the configured local owner of every course can use these tools. Mixed-tenant databases are rejected; this is a local single-owner feature, not a production administrator interface.

## Create and keep a backup

1. Click **Create backup** and wait for it to finish.
2. Use **Verify backup** to check the saved archive's records and file checksums.
3. Choose **Download backup** and keep the downloaded copy on another trusted device/location if you need protection from losing this computer.

The app keeps private archives under `.local/backups` by default. They contain private papers and grades and are not encrypted or signed. Checksums detect damage; they do not prove who produced an archive. Use trusted AdaptiveGrade archives. Configuration, `.env`, API credentials, logs, unrelated/orphan storage files and `Codex_Documents` are not collected. User-entered content is preserved exactly, so a secret pasted into an answer remains part of that answer.

A PostgreSQL repeatable-read snapshot ties records to the original blobs it references. Uploads committed later are excluded. Original bytes must match their stored size/hash or the backup fails without publishing a ready archive. You can keep working in the original app; its workers continue independently. Backup/import/restore operations themselves run synchronously, one at a time; wait for the result before closing the tab. After a lost response, refresh the saved list before starting another operation.

## Restore a separate copy

1. If necessary, use **Import backup** to upload a previously downloaded `.agbackup.zip`.
2. Click **Restore copy**, check the contents summary, acknowledge creation of a separate copy, then choose **Create recovery copy**.
3. The app creates a new PostgreSQL database and a new file directory, migrates it using the app's own schema code, restores typed data and checks the restored rows/files against the snapshot. Original rubric locks and history guards remain installed. The active workspace is never cleared, merged or overwritten.
4. In the project folder run the command shown for that copy:

```sh
make recovery-serve COPY=<recovery-copy-UUID>
```

Open <http://127.0.0.1:8001>. This inspection server serves the built frontend itself; it does not use the main Vite proxy. It opens the recovered database and files read-only, with both workers and all paid features off. Browse rubrics, original answers and saved marks. The API rejects writes, and PostgreSQL connections default to read-only transactions. The normal app remains available at its original address. Stop this viewer with Ctrl-C when finished.

After checking the recovered work, you may choose to work in that copy instead:

```sh
make recovery-open COPY=<recovery-copy-UUID>
```

This is an explicit opt-in to editing that separate database. It enables the local offline workers and marks the UI **Recovered workspace**. It still forces paid grading and vision off, and does not rewrite `.env` or the original workspace. Stop any other viewer using port 8001 first. Original and recovered workspaces do not merge automatically; use the one whose work you intend to continue. Pending offline jobs can recover by lease expiry. Unknown provider charges and legacy synchronous jobs are preserved without being redispatched.

Recovery copy creation needs a local PostgreSQL role allowed to create databases. It accepts one explicit loopback host or Unix socket, not service files, remote hosts or multi-host routing. Recovery metadata stores local connection hints, never a password. Inspection uses the current database password/configuration when one is required. If credentials were lost, configure the local PostgreSQL connection separately; they are deliberately not recoverable from this archive.

## Format and limits

Version 1 is a ZIP_STORED archive of a manifest, typed JSONL table data and referenced file blobs. It contains no SQL dump, SQL functions, executable scripts or arbitrary extraction destinations. Archive member names are allowlisted; traversal, symlinks, duplicate members/IDs, cross-tenant records, unsupported compression and incompatible schemas are rejected. Database foreign keys/checks also validate the restore transaction, which rolls back on failure. Approved rubrics are inserted temporarily as drafts so their question rows can be restored through the normal database guards, then finalized to the exact original approval metadata before publication.

Current limits are 4 GiB per archive by default, 16 MiB per record/manifest, one million rows and 100,100 members. The installed app must have the same schema revision as the backup; this version does not translate older backup schemas. A failed recovery copy stays unavailable; its newly created database is removed when possible, without force-disconnecting anyone. The original is unaffected. Partial/failed artifacts can remain private in the catalog; automatic retention/deletion is not implemented.

Private directories use 0700, archives/metadata/files use 0600, and completed writes are flushed before ready metadata is published. Keep downloaded archives private too. Backup files on the same computer are useful recovery points but do not protect against device loss.

Configuration (change `.env` yourself only if desired):

```dotenv
BACKUP_ROOT=.local/backups
RECOVERY_ROOT=.local/recovery
BACKUP_MAX_BYTES=4294967296
```

`RECOVERY_READ_ONLY` and `RECOVERY_COPY_ID` are set by the recovery launcher; normal app operation uses false/empty defaults. No migration is needed for backup catalogs, which live outside the application database.

## CLI and API

`make backup` creates a backup using the configured `DATABASE_URL` and `STORAGE_ROOT`. If your running API uses environment overrides, supply the same overrides to this CLI. In-app backup buttons already use the running app's connection.

```sh
uv run python -m backend.app.backup_cli verify <backup-UUID>
uv run python -m backend.app.backup_cli restore-copy <backup-UUID>
```

Authenticated local-owner endpoints under `/api/v1/local-backups`:

- `GET /`: latest 50 saved archives and recovery copies, with counts and limits.
- `POST /`: create; body `idempotency_key`.
- `POST /import`: raw ZIP bytes with an `Idempotency-Key` header.
- `GET /{id}/download`: private attachment after checksum verification.
- `POST /{id}/verify`: verify records and blobs.
- `POST /{id}/restore-copy`: `idempotency_key`, `confirm_copy: true`.

Repeated successful requests with the same key replay their completed result. A changed import under the same key is rejected. Failed/interrupted operations need a new request after checking the saved list. Catalog state is local; database-only copies are insufficient without the referenced files. User accounts, deployment, AI improvements and broader document support remain separate work.
