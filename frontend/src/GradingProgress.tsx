import { useEffect, useRef, useState } from "react";
import { api, key, readable } from "./api";
import type { BackgroundRun, GradingJob } from "./api";
import { statusLabel, statusTone, gradingStateLabel } from "./workflow";

interface Props {
  assignmentId: string;
  initialRunId: string;
  selectionRequest?: number;
  busy: boolean;
  refreshSubmissions: () => Promise<void>;
  openResults: (id: string) => void;
  onComplete?: (id: string) => void;
}
export default function GradingProgress({
  assignmentId,
  initialRunId,
  selectionRequest = 0,
  busy,
  refreshSubmissions,
  openResults,
  onComplete,
}: Props) {
  const [runs, setRuns] = useState<{ id: string; created_at: string }[]>([]);
  const [selected, setSelected] = useState(initialRunId);
  const [run, setRun] = useState<BackgroundRun | null>(null);
  const [reload, setReload] = useState(0);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [browsingHistory, setBrowsingHistory] = useState(false);
  const [history, setHistory] = useState<GradingJob | null>(null);
  const activeAction = useRef(false);
  const completed = useRef(new Set<string>());
  const completion = useRef(onComplete);
  completion.current = onComplete;
  const lastProgress = useRef("");
  const refresh = useRef(refreshSubmissions);
  refresh.current = refreshSubmissions;
  const disabled = busy || working;

  useEffect(() => {
    if (initialRunId) {
      setSelected(initialRunId);
      setHistory(null);
    }
  }, [initialRunId, selectionRequest]);
  useEffect(() => {
    let active = true;
    void api
      .json<{ id: string; created_at: string }[]>(
        `/assignments/${assignmentId}/grading-runs`,
      )
      .then((rows) => {
        if (active) {
          setRuns(rows);
          setSelected((id) => id || rows[0]?.id || "");
        }
      })
      .catch((e: Error) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [assignmentId, initialRunId, reload]);
  useEffect(() => {
    if (!selected) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const result = await api.json<BackgroundRun>(`/runs/${selected}`);
        if (!active) return;
        setRun(result);
        const signature = `${result.id}:${result.revision}:${JSON.stringify(result.counts)}`;
        if (signature !== lastProgress.current) {
          await refresh.current();
          if (active) lastProgress.current = signature;
        }
        if (
          active &&
          result.id === initialRunId &&
          result.status === "COMPLETED" &&
          !completed.current.has(result.id)
        ) {
          const paper = result.jobs.find((job) => job.status === "SUCCEEDED");
          if (paper && completion.current) {
            completed.current.add(result.id);
            completion.current(paper.submission_id);
          }
        }
      } catch (e) {
        if (active) setError((e as Error).message);
      }
      if (active) timer = setTimeout(() => void poll(), 2000);
    };
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [selected, reload]);
  const perform = async (operation: () => Promise<void>) => {
    if (activeAction.current || busy) return;
    activeAction.current = true;
    setWorking(true);
    setError("");
    try {
      await operation();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      activeAction.current = false;
      setWorking(false);
      setReload((n) => n + 1);
    }
  };
  const act = (job: GradingJob, action: "retry" | "cancel") =>
    perform(async () => {
      await api.json(`/grading-jobs/${job.id}/actions`, "POST", {
        action,
        expected_revision: job.revision,
        idempotency_key: key(),
      });
      setHistory(null);
    });
  const current = run?.id === selected ? run : null;
  if (!selected && !runs.length && !error) return null;
  if (!initialRunId && current?.status === "COMPLETED" && !browsingHistory)
    return (
      <details className="saved-grading">
        <summary>Earlier grading sessions</summary>
        <button
          className="secondary"
          disabled={disabled}
          onClick={() => setBrowsingHistory(true)}
        >
          View saved grading
        </button>
      </details>
    );
  return (
    <section
      className="card grading-progress"
      aria-label="Background grading progress"
    >
      <div className="section-heading">
        <div>
          <h3>Grading progress</h3>
          <p className="muted">
            Your papers are checked in the background. You can leave this page
            and return later.
          </p>
        </div>
      </div>
      {error && (
        <div className="alert error" role="alert">
          {error}
        </div>
      )}
      <details>
        <summary>Earlier grading sessions</summary>
        <div className="row wrap">
          <label>
            Saved grading session
            <select
              value={selected}
              disabled={disabled}
              onChange={(e) => {
                setSelected(e.target.value);
                setHistory(null);
                setError("");
              }}
            >
              {!selected && <option value="">No earlier grading</option>}
              {selected && !runs.some((r) => r.id === selected) && (
                <option value={selected}>Current session</option>
              )}
              {runs.map((row) => (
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
            Refresh grading progress
          </button>
          {current && (
            <button
              className="secondary"
              disabled={
                disabled ||
                !current.jobs.some((j) =>
                  ["QUEUED", "PROCESSING", "FAILED"].includes(j.status),
                )
              }
              onClick={() =>
                void perform(async () => {
                  await api.json(`/runs/${current.id}/cancel`, "POST", {
                    action: "cancel",
                    expected_revision: current.revision,
                    idempotency_key: key(),
                  });
                  setHistory(null);
                })
              }
            >
              Cancel unfinished papers
            </button>
          )}
        </div>
      </details>
      {!selected && (
        <p className="fine-print">
          Select confirmed papers below and choose Grade selected. Finished
          results always need instructor approval.
        </p>
      )}
      {current && (
        <>
          {!current.worker_enabled && (
            <p className="alert">
              Grading is paused. Your work is saved; ask the person running this
              workspace to resume it.
            </p>
          )}
          <p role="status">
            {gradingStateLabel(current.status)} · {current.finished} of{" "}
            {current.jobs.length} papers processed
          </p>
          <progress
            aria-label="Grading completion"
            value={current.finished}
            max={current.jobs.length}
          />
          <p className="fine-print">
            Review completed papers before approving their marks. Any stopped or
            unsuccessful papers can be tried again; saved results are kept.
          </p>
          <div className="table-scroll">
            <table aria-label="Grading job progress">
              <thead>
                <tr>
                  <th>Paper</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {current.jobs.map((job) => (
                  <tr key={job.id}>
                    <td>
                      <strong>{job.pseudonym}</strong>
                      {job.status === "SUCCEEDED" && (
                        <p>
                          <span
                            className={`badge status-${statusTone(job.submission_status)}`}
                          >
                            {statusLabel(job.submission_status)}
                          </span>
                        </p>
                      )}
                    </td>
                    <td>
                      {gradingStateLabel(job.status)}
                      {job.error_message && (
                        <p role="alert">{job.error_message}</p>
                      )}
                    </td>
                    <td>
                      <div className="job-actions">
                        {["FAILED", "CANCELLED"].includes(job.status) && (
                          <button
                            disabled={
                              disabled ||
                              !["READY", "FAILED"].includes(
                                job.submission_status,
                              )
                            }
                            onClick={() => void act(job, "retry")}
                          >
                            Retry grading: {job.pseudonym}
                          </button>
                        )}
                        {["QUEUED", "PROCESSING", "FAILED"].includes(
                          job.status,
                        ) && (
                          <button
                            className="secondary"
                            disabled={disabled}
                            onClick={() => void act(job, "cancel")}
                          >
                            Cancel grading: {job.pseudonym}
                          </button>
                        )}
                        {job.status === "SUCCEEDED" && (
                          <button
                            disabled={disabled}
                            onClick={() => openResults(job.submission_id)}
                          >
                            Review results: {job.pseudonym}
                          </button>
                        )}
                        {job.attempt_count > 0 && (
                          <button
                            className="text-button"
                            disabled={disabled}
                            onClick={() =>
                              void perform(async () =>
                                setHistory(
                                  await api.json(`/grading-jobs/${job.id}`),
                                ),
                              )
                            }
                          >
                            Grading history: {job.pseudonym}
                          </button>
                        )}
                      </div>
                      {history?.id === job.id && (
                        <ol>
                          {history.attempts?.map((attempt) => (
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
