import { useEffect, useState } from "react";
import { api, key } from "./api";
import type { BackupCatalog, LocalBackup } from "./api";

interface Props {
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
}
const size = (bytes: number) =>
  bytes < 1024 * 1024
    ? `${Math.ceil(bytes / 1024)} KB`
    : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
export default function BackupWorkspace({ busy, perform }: Props) {
  const [catalog, setCatalog] = useState<BackupCatalog | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [importKey, setImportKey] = useState(key);
  const [notice, setNotice] = useState("");
  const [action, setAction] = useState("");
  const [restore, setRestore] = useState<{
    backup: LocalBackup;
    token: string;
  } | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const refresh = async () =>
    setCatalog(await api.json<BackupCatalog>("/local-backups"));
  useEffect(() => {
    void perform(refresh);
  }, [perform]);
  const run = async (label: string, operation: () => Promise<void>) => {
    setAction(label);
    setNotice("");
    try {
      await perform(operation);
    } finally {
      setAction("");
    }
  };
  return (
    <section className="backup-workspace">
      <div className="page-heading">
        <div>
          <p className="eyebrow">LOCAL WORKSPACE</p>
          <h1>Backups & recovery</h1>
          <p className="muted">
            Keep your papers, rubrics, grades and saved jobs together.
          </p>
        </div>
      </div>
      <div className="alert">
        Backups contain private papers and grades. Store downloaded copies
        somewhere you trust. API configuration and your .env file are excluded.
      </div>
      {action && <p role="status">{action} Please wait until this finishes.</p>}
      {notice && (
        <div className="alert success" role="status">
          {notice}
        </div>
      )}
      <div className="backup-actions-grid">
        <article className="card backup-card">
          <h2>Create a backup</h2>
          <p>
            Save one snapshot of this workspace and every upload it references.
            Your current work stays active.
          </p>
          <button
            disabled={busy}
            onClick={() =>
              void run("Creating backup…", async () => {
                await api.json("/local-backups", "POST", {
                  idempotency_key: key(),
                });
                await refresh();
                setNotice(
                  "Backup saved. Download it below to keep a separate copy.",
                );
              })
            }
          >
            Create backup
          </button>
        </article>
        <article className="card backup-card">
          <h2>Import a saved backup</h2>
          <p>
            Choose an AdaptiveGrade backup archive. Import checks its records
            and files before adding it to the list.
          </p>
          <label>
            Backup archive
            <input
              type="file"
              accept=".zip,application/zip"
              disabled={busy}
              onChange={(e) => {
                setFile(e.target.files?.[0] ?? null);
                setImportKey(key());
              }}
            />
          </label>
          <button
            className="secondary"
            disabled={
              busy ||
              !file ||
              (!!catalog && file.size > catalog.max_archive_bytes)
            }
            onClick={() =>
              void run("Importing and verifying backup…", async () => {
                await api.uploadBackup(file!, importKey);
                await refresh();
                setFile(null);
                setNotice(
                  "Backup imported and verified. You can restore it as a separate recovery copy.",
                );
              })
            }
          >
            Import backup
          </button>
          {file && catalog && file.size > catalog.max_archive_bytes && (
            <p role="alert">
              This archive exceeds the {size(catalog.max_archive_bytes)} limit.
            </p>
          )}
        </article>
      </div>
      {restore && (
        <section
          className="card restore-confirmation"
          aria-label="Restore confirmation"
        >
          <h2>Restore a separate copy</h2>
          <p>
            This snapshot contains {restore.backup.row_counts?.assignments ?? 0}{" "}
            assignments, {restore.backup.row_counts?.submissions ?? 0}{" "}
            submissions and {restore.backup.file_count ?? 0} uploaded files.
          </p>
          <p>
            A new database and file directory will be created. Your current
            workspace stays unchanged. The recovered copy opens read-only, with
            workers and paid features disabled.
          </p>
          <label className="checkbox-label">
            <input
              type="checkbox"
              disabled={busy}
              checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)}
            />
            I want to create a separate read-only recovery copy.
          </label>
          <div className="actions">
            <button
              disabled={busy || !confirmed}
              onClick={() =>
                void run(
                  "Restoring and checking the recovery copy…",
                  async () => {
                    await api.json(
                      `/local-backups/${restore.backup.id}/restore-copy`,
                      "POST",
                      { idempotency_key: restore.token, confirm_copy: true },
                    );
                    setRestore(null);
                    await refresh();
                    setNotice(
                      "Recovery copy created and checked. Your original workspace is still active.",
                    );
                  },
                )
              }
            >
              Create recovery copy
            </button>
            <button
              className="secondary"
              disabled={busy}
              onClick={() => setRestore(null)}
            >
              Cancel
            </button>
          </div>
        </section>
      )}
      <div className="section-heading">
        <h2>Saved backups</h2>
        <button
          className="secondary"
          disabled={busy}
          onClick={() => void run("Refreshing…", refresh)}
        >
          Refresh backups
        </button>
      </div>
      {!catalog?.backups.length ? (
        <div className="empty small">
          No backups saved yet. Create one above.
        </div>
      ) : (
        <div className="card table-scroll">
          <table aria-label="Saved backups">
            <thead>
              <tr>
                <th>Snapshot</th>
                <th>Contents</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {catalog.backups.map((backup) => (
                <tr key={backup.id}>
                  <td>
                    <strong>
                      {new Date(
                        backup.snapshot_at ?? backup.created_at,
                      ).toLocaleString()}
                    </strong>
                    <small>
                      {backup.kind === "imported"
                        ? "Imported"
                        : "Created locally"}{" "}
                      · {backup.status.toLowerCase()}
                    </small>
                  </td>
                  <td>
                    {backup.status === "READY" ? (
                      <>
                        {backup.row_counts?.assignments ?? 0}{" "}
                        {backup.row_counts?.assignments === 1
                          ? "assignment"
                          : "assignments"}{" "}
                        · {backup.row_counts?.submissions ?? 0}{" "}
                        {backup.row_counts?.submissions === 1
                          ? "submission"
                          : "submissions"}
                        <br />
                        {backup.file_count} files ·{" "}
                        {size(backup.size_bytes ?? 0)}
                      </>
                    ) : (
                      "This backup did not finish. Create a new backup after checking the error."
                    )}
                  </td>
                  <td>
                    <div className="job-actions">
                      {backup.status === "READY" && (
                        <a
                          className="button-link secondary"
                          href={`/api/v1/local-backups/${backup.id}/download`}
                        >
                          Download backup
                        </a>
                      )}
                      <button
                        className="secondary"
                        disabled={busy || backup.status !== "READY"}
                        onClick={() =>
                          void run("Verifying backup…", async () => {
                            await api.json(
                              `/local-backups/${backup.id}/verify`,
                              "POST",
                            );
                            setNotice(
                              "Backup verified: the archived records and uploaded files match their checksums.",
                            );
                          })
                        }
                      >
                        Verify backup
                      </button>
                      <button
                        className="secondary"
                        disabled={busy || backup.status !== "READY"}
                        onClick={() => {
                          setRestore({ backup, token: key() });
                          setConfirmed(false);
                        }}
                      >
                        Restore copy
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <h2 className="recovery-heading">Recovery copies</h2>
      {!catalog?.copies.length ? (
        <p className="muted">
          Restored copies will appear here. Creating a copy never switches the
          active workspace.
        </p>
      ) : (
        <div className="recovery-copies">
          {catalog.copies.map((copy) => (
            <article className="card backup-card" key={copy.id}>
              <h3>{new Date(copy.created_at).toLocaleString()}</h3>
              <p>
                {copy.status === "READY"
                  ? "Verified read-only recovery copy"
                  : "Recovery did not finish; the original workspace is unchanged."}
              </p>
              {copy.status === "READY" && (
                <>
                  <p>
                    To inspect this copy, run this command from the project
                    folder, then open{" "}
                    <a
                      href="http://127.0.0.1:8001"
                      target="_blank"
                      rel="noreferrer"
                    >
                      the read-only recovery viewer
                    </a>
                    .
                  </p>
                  <pre>
                    <code>{`make recovery-serve COPY=${copy.id}`}</code>
                  </pre>
                  <p>
                    After checking it, close the viewer and use the recovered
                    workspace locally with:
                  </p>
                  <pre>
                    <code>{`make recovery-open COPY=${copy.id}`}</code>
                  </pre>
                  <p className="fine-print">
                    The main app stays at its usual address. Close the viewer's
                    terminal process when you finish inspecting.
                  </p>
                </>
              )}
            </article>
          ))}
        </div>
      )}
      <p className="fine-print">
        Copies are local to this computer. Import accepts matching app/schema
        versions. For a failed or interrupted operation, refresh the list before
        starting another request.
      </p>
    </section>
  );
}
