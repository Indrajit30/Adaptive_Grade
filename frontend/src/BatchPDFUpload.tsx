import { useEffect, useRef, useState } from "react";
import { api, key, readable } from "./api";
import type { IntakeBatch, IntakeJob } from "./api";

interface Props {
  assignmentId: string;
  rubricId: string;
  maxFileBytes: number;
  maxBatchBytes: number;
  busy: boolean;
  openMapping: (documentId: string, pseudonym: string) => void;
  showGrades: (submissionId: string) => void;
}
type SelectedFile = { client_key: string; file: File; pseudonym: string };

export default function BatchPDFUpload({
  assignmentId,
  rubricId,
  maxFileBytes,
  maxBatchBytes,
  busy,
  openMapping,
  showGrades,
}: Props) {
  const [files, setFiles] = useState<SelectedFile[]>([]);
  const [frozen, setFrozen] = useState(false);
  const [pickerKey, setPickerKey] = useState(0);
  const manifest = useRef<object | null>(null);
  const [batchIds, setBatchIds] = useState<
    { id: string; created_at: string }[]
  >([]);
  const [selectedId, setSelectedId] = useState("");
  const [batch, setBatch] = useState<IntakeBatch | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [fileErrors, setFileErrors] = useState<Record<string, string>>({});
  const [reload, setReload] = useState(0);
  const [history, setHistory] = useState<{
    id: string;
    attempts: NonNullable<IntakeJob["attempts"]>;
  } | null>(null);
  const running = useRef(false);
  const disabled = busy || working;

  useEffect(() => {
    let active = true;
    void api
      .json<{ id: string; created_at: string }[]>(
        `/assignments/${assignmentId}/intake-batches`,
      )
      .then((rows) => {
        if (!active) return;
        setBatchIds(rows);
        setSelectedId((id) => id || rows[0]?.id || "");
      })
      .catch((e: Error) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [assignmentId, reload]);

  useEffect(() => {
    if (!selectedId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const result = await api.json<IntakeBatch>(
          `/intake-batches/${selectedId}`,
        );
        if (active) setBatch(result);
      } catch (e) {
        if (active) setError((e as Error).message);
      }
      if (active) timer = setTimeout(() => void poll(), 2500);
    };
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [selectedId, reload]);

  const run = async (operation: () => Promise<void>) => {
    if (running.current || busy) return;
    running.current = true;
    setWorking(true);
    setError("");
    try {
      await operation();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      running.current = false;
      setWorking(false);
      setReload((n) => n + 1);
    }
  };
  const sendFile = async (job: IntakeJob, file: File) => {
    if (file.size !== job.expected_size)
      throw new Error("Select the original PDF with the recorded size.");
    if (file.size > maxFileBytes)
      throw new Error("PDF exceeds the per-file limit.");
    await api.uploadPDF(`/intake-jobs/${job.id}/file`, file, job.id);
    setFileErrors((rows) => ({ ...rows, [job.id]: "" }));
  };
  const submit = () =>
    run(async () => {
      if (!manifest.current) {
        if (!files.length || files.length > 100)
          throw new Error("Select between 1 and 100 PDFs.");
        if (
          files.some(({ file }) => file.size > maxFileBytes || file.size === 0)
        )
          throw new Error("A PDF is empty or exceeds the per-file limit.");
        if (
          files.reduce((sum, item) => sum + item.file.size, 0) > maxBatchBytes
        )
          throw new Error("These files exceed the total upload limit.");
        manifest.current = {
          rubric_version_id: rubricId,
          idempotency_key: key(),
          files: files.map((item) => ({
            client_key: item.client_key,
            display_name: item.file.name,
            size_bytes: item.file.size,
            pseudonym: item.pseudonym,
          })),
        };
        setFrozen(true);
      }
      // Reuse the exact manifest after a lost response; the server returns the same batch.
      const created = await api.json<IntakeBatch>(
        `/assignments/${assignmentId}/intake-batches`,
        "POST",
        manifest.current,
      );
      setSelectedId(created.id);
      setBatch(created);
      setHistory(null);
      for (const job of created.jobs) {
        if (job.status !== "AWAITING_UPLOAD") continue;
        const local = files.find((item) => item.client_key === job.client_key);
        if (!local) continue;
        try {
          await sendFile(job, local.file);
        } catch (e) {
          setFileErrors((rows) => ({
            ...rows,
            [job.id]: (e as Error).message,
          }));
        }
      }
    });
  const action = (job: IntakeJob, name: "retry" | "cancel") =>
    run(async () => {
      await api.json(`/intake-jobs/${job.id}/actions`, "POST", {
        action: name,
        expected_revision: job.revision,
        idempotency_key: key(),
      });
      setHistory(null);
    });

  return (
    <section className="card batch-intake">
      <h3>Multiple PDFs</h3>
      <p>
        Upload up to 100 papers. Each PDF is extracted locally and saved
        separately. Review its pages and confirm its question mapping before
        grading.
      </p>
      <p className="muted">
        Up to {Math.floor(maxFileBytes / 1024 / 1024)} MB per file and{" "}
        {Math.floor(maxBatchBytes / 1024 / 1024)} MB in one upload. Student
        labels are optional until mapping confirmation. Progress is saved on the
        server; files that were never uploaded must be selected again after
        reopening.
      </p>
      {error && <div role="alert">{error}</div>}
      <label>
        PDF files
        <input
          type="file"
          key={pickerKey}
          multiple
          accept=".pdf,application/pdf"
          disabled={disabled || frozen}
          onChange={(e) => {
            setFiles(
              Array.from(e.target.files ?? []).map((file) => ({
                file,
                client_key: key(),
                pseudonym: "",
              })),
            );
            setFileErrors({});
            setError("");
          }}
        />
      </label>
      {files.length > 0 && (
        <ul className="batch-file-list">
          {files.map((item, i) => (
            <li key={item.client_key}>
              <span>{item.file.name}</span>
              <label>
                Student label for file {i + 1}
                <input
                  maxLength={80}
                  value={item.pseudonym}
                  disabled={disabled || frozen}
                  onChange={(e) =>
                    setFiles((rows) =>
                      rows.map((row, index) =>
                        index === i
                          ? { ...row, pseudonym: e.target.value }
                          : row,
                      ),
                    )
                  }
                />
              </label>
            </li>
          ))}
        </ul>
      )}
      <div className="row wrap">
        <button
          disabled={disabled || files.length === 0}
          onClick={() => void submit()}
        >
          {working
            ? "Saving…"
            : frozen
              ? "Resume selected uploads"
              : "Upload batch"}
        </button>
        {frozen && (
          <button
            className="secondary"
            disabled={disabled}
            onClick={() => {
              manifest.current = null;
              setFrozen(false);
              setFiles([]);
              setPickerKey((n) => n + 1);
              setFileErrors({});
            }}
          >
            Start another batch
          </button>
        )}
      </div>
      <div className="row wrap">
        <label>
          Saved upload group
          <select
            value={selectedId}
            disabled={disabled}
            onChange={(e) => {
              setSelectedId(e.target.value);
              setBatch(null);
              setHistory(null);
              setError("");
            }}
          >
            {!batchIds.some((row) => row.id === selectedId) && selectedId && (
              <option value={selectedId}>Current upload group</option>
            )}
            {!selectedId && <option value="">No saved upload groups</option>}
            {batchIds.map((row) => (
              <option key={row.id} value={row.id}>
                {new Date(row.created_at).toLocaleString()}
              </option>
            ))}
          </select>
        </label>
        <button
          className="secondary"
          disabled={disabled}
          onClick={() => {
            setError("");
            setReload((n) => n + 1);
          }}
        >
          Refresh progress
        </button>
      </div>
      {batch && batch.id === selectedId && (
        <>
          {!batch.worker_enabled && (
            <div role="status">
              Reading papers is paused. Your uploads are saved; ask the person
              running this workspace to resume it.
            </div>
          )}
          <p aria-live="polite">
            {readable(batch.status)} · {batch.extraction_finished} of{" "}
            {batch.jobs.length} papers read
          </p>
          <progress
            value={batch.extraction_finished}
            max={batch.jobs.length}
            aria-label="PDF extraction progress"
          />
          <p className="muted">
            Check each paper’s answers before continuing to grading.
          </p>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Paper</th>
                  <th>Progress</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {batch.jobs.map((job) => (
                  <tr key={job.id}>
                    <td>
                      {job.display_name}
                      <br />
                      <span className="muted">
                        {job.pseudonym || "Student label needed"}
                      </span>
                    </td>
                    <td>
                      {(
                        {
                          AWAITING_UPLOAD: "Waiting for file",
                          QUEUED: "Waiting to read",
                          EXTRACTING: "Reading paper",
                          REVIEW_REQUIRED: "Check answers",
                          READY_FOR_GRADING: "Ready to grade",
                          FAILED: "Needs another try",
                          CANCELLED: "Stopped",
                        } as Record<string, string>
                      )[job.stage] ?? readable(job.stage)}
                      <br />
                      {job.attempt_count} extraction attempts
                      {job.error_message && (
                        <p role="alert">{job.error_message}</p>
                      )}
                      {fileErrors[job.id] && (
                        <p role="alert">{fileErrors[job.id]}</p>
                      )}
                    </td>
                    <td>
                      <div className="row wrap">
                        {job.status === "AWAITING_UPLOAD" && (
                          <label>
                            Resume file for {job.display_name}
                            <input
                              type="file"
                              accept=".pdf,application/pdf"
                              disabled={disabled}
                              onChange={(e) => {
                                const file = e.target.files?.[0];
                                e.target.value = "";
                                if (file) void run(() => sendFile(job, file));
                              }}
                            />
                          </label>
                        )}
                        {["FAILED", "CANCELLED"].includes(job.status) && (
                          <button
                            disabled={disabled}
                            onClick={() => void action(job, "retry")}
                          >
                            Retry {job.display_name}
                          </button>
                        )}
                        {!["SUCCEEDED", "CANCELLED"].includes(job.status) && (
                          <button
                            className="secondary"
                            disabled={disabled}
                            onClick={() => void action(job, "cancel")}
                          >
                            Cancel {job.display_name}
                          </button>
                        )}
                        {job.document_id && !job.submission_id && (
                          <button
                            disabled={disabled}
                            onClick={() =>
                              openMapping(job.document_id!, job.pseudonym)
                            }
                          >
                            Review mapping: {job.display_name}
                          </button>
                        )}
                        {job.submission_id && (
                          <button
                            disabled={disabled}
                            onClick={() => showGrades(job.submission_id!)}
                          >
                            View submission: {job.display_name}
                          </button>
                        )}
                        {job.attempt_count > 0 && (
                          <button
                            className="secondary"
                            disabled={disabled}
                            onClick={() =>
                              void run(async () => {
                                const result = await api.json<IntakeJob>(
                                  `/intake-jobs/${job.id}`,
                                );
                                setHistory({
                                  id: job.id,
                                  attempts: result.attempts ?? [],
                                });
                              })
                            }
                          >
                            History: {job.display_name}
                          </button>
                        )}
                      </div>
                      {history?.id === job.id && (
                        <ol>
                          {history.attempts.map((attempt) => (
                            <li key={attempt.number}>
                              Attempt {attempt.number}:{" "}
                              {readable(attempt.status)}
                              {attempt.error_code
                                ? ` (${attempt.error_code})`
                                : ""}
                            </li>
                          ))}
                        </ol>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
