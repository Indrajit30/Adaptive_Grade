import { useEffect, useRef, useState } from "react";
import { api, key } from "./api";
import type { PDFDocument, RecognitionJob } from "./api";

const active = (job: RecognitionJob | null) =>
  job?.status === "QUEUED" || job?.status === "PROCESSING";

export default function AutomaticReading({
  document,
  busy,
  perform,
  onUpdate,
  onReviewAnswers,
  onPageSelect,
  reviewedPages = [],
}: {
  document: PDFDocument;
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  onUpdate: (value: PDFDocument) => void;
  onReviewAnswers?: () => void;
  onPageSelect?: (page: number) => void;
  reviewedPages?: number[];
}) {
  const [job, setJob] = useState(document.recognition_job ?? null);
  const [paid, setPaid] = useState(false);
  const [authorized, setAuthorized] = useState(false);
  const [cap, setCap] = useState(
    String(
      Math.min(0.5, Number(document.transcription_request_limit_usd ?? 0.5)),
    ),
  );
  const [error, setError] = useState("");
  const token = useRef(key());
  const update = useRef(onUpdate);
  update.current = onUpdate;
  const docId = document.id;
  const jobId = active(job) ? job!.id : null;

  useEffect(() => {
    if (!jobId) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const value = await api.json<PDFDocument>(`/documents/${docId}`);
        if (!alive) return;
        const next = value.recognition_job ?? null;
        setJob(next);
        update.current(value);
        setError("");
        if (active(next)) timer = setTimeout(() => void poll(), 1500);
      } catch (e) {
        if (alive) {
          setError((e as Error).message);
          timer = setTimeout(() => void poll(), 4000);
        }
      }
    };
    void poll();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [docId, jobId]);

  const running = active(job);
  const readings = document.reading_suggestions ?? [];
  const checked = document.checked_readings ?? [];
  const unreadQuestions = document.questions.filter(
    (q) =>
      !readings.some((r) => r.question_id === q.id) &&
      !checked.some((r) => r.question_id === q.id) &&
      !document.suggested_answers.some(
        (a) => a.question_id === q.id && a.ranges.some((r) => r.end > r.start),
      ),
  );
  const unreadPages = [
    ...new Set(
      (job?.progress.flags ?? [])
        .filter((f) =>
          ["QUESTION_MAPPING_NEEDS_REVIEW", "BUDGET_LIMIT"].includes(f.code),
        )
        .map((f) => f.page)
        .filter((page) => !reviewedPages.includes(page)),
    ),
  ];
  const needsHelp =
    !running &&
    (job?.status === "CANCELLED" ||
      unreadQuestions.length > 0 ||
      unreadPages.length > 0 ||
      job?.status === "FAILED");
  const tone = running ? "working" : needsHelp ? "help" : "review";
  return (
    <section
      className={`automatic-reading reading-overview reading-overview--${job ? tone : "start"}`}
      aria-label="Automatic paper reading"
    >
      {!job ? (
        <>
          <h4>Read handwritten answers</h4>
          <p>AI reads the paper. You check the answers before grading.</p>
          <div className="reading-consent">
            <label>
              Reading budget (US$)
              <input
                type="number"
                min="0.01"
                step="0.01"
                max={document.transcription_request_limit_usd ?? "0.50"}
                value={cap}
                onChange={(e) => setCap(e.target.value)}
                disabled={busy}
              />
            </label>
            <label className="check-row">
              <input
                type="checkbox"
                checked={paid}
                disabled={busy}
                onChange={(e) => setPaid(e.target.checked)}
              />
              I allow paid AI reading within this limit.
            </label>
            <label className="check-row">
              <input
                type="checkbox"
                checked={authorized}
                disabled={busy}
                onChange={(e) => setAuthorized(e.target.checked)}
              />
              I have permission to send this paper to OpenAI.
            </label>
          </div>
          <button
            disabled={busy || !paid || !authorized || !(Number(cap) > 0)}
            onClick={() =>
              void perform(async () => {
                const result = await api.json<RecognitionJob>(
                  `/documents/${docId}/recognition-jobs`,
                  "POST",
                  {
                    idempotency_key: token.current,
                    spend_cap_usd: cap,
                    allow_live: paid,
                    content_authorized: authorized,
                  },
                );
                setJob(result);
              })
            }
          >
            Read paper
          </button>
          <p className="fine-print">
            Reading uses your workspace budget. Uploading a file does not start
            a paid reading.
          </p>
        </>
      ) : (
        <>
          <div
            className="reading-overview-heading"
            role="status"
            aria-live="polite"
          >
            <span className={`review-badge review-badge--${tone}`}>
              {running
                ? "Reading in progress"
                : needsHelp
                  ? "Needs your help"
                  : "Ready to check"}
            </span>
            <h4>
              {running
                ? "Reading your paper…"
                : job.status === "CANCELLED"
                  ? "Reading stopped"
                  : needsHelp
                    ? "Some answers have not been read"
                    : "Your answers are ready to review"}
            </h4>
            {running ? (
              <p>
                Page{" "}
                {Math.min(job.progress.page_index + 1, job.progress.page_count)}{" "}
                of {job.progress.page_count}. You can leave this page and
                return.
              </p>
            ) : (
              <p>
                {document.questions.length > 0
                  ? `${document.questions.length - unreadQuestions.length} of ${document.questions.length} questions have answer text. `
                  : ""}
                Check each answer against the original before saving.
              </p>
            )}
          </div>
          {running && (
            <progress
              max={job.progress.page_count}
              value={job.progress.completed_pages}
              aria-label="Paper reading progress"
            />
          )}
          {!running && unreadQuestions.length > 0 && (
            <p className="reading-important">
              Still needs reading:{" "}
              <strong>{unreadQuestions.map((q) => q.id).join(", ")}</strong>.
              These answers have not been marked blank.
            </p>
          )}
          {!running && unreadPages.length > 0 && (
            <div className="unread-pages">
              <strong>Pages that were not read:</strong>
              <div className="row wrap">
                {unreadPages.map((page) =>
                  onPageSelect ? (
                    <button
                      key={page}
                      className="secondary"
                      disabled={busy}
                      onClick={() => onPageSelect(page)}
                    >
                      View page {page}
                    </button>
                  ) : (
                    <span key={page}>Page {page}</span>
                  ),
                )}
              </div>
            </div>
          )}
          {job.progress.flags.some((f) => f.code === "BUDGET_LIMIT") && (
            <p className="reading-important">
              The reading budget was reached. Saved answers are still available.
            </p>
          )}
          {job.status === "FAILED" && (
            <p role="alert">
              Reading stopped unexpectedly. Your saved answers are safe.
            </p>
          )}
          {!running && onReviewAnswers && (
            <button disabled={busy} onClick={onReviewAnswers}>
              Review answers
            </button>
          )}
          {running && (
            <button
              className="secondary"
              disabled={busy}
              onClick={() =>
                void perform(async () => {
                  setJob(
                    await api.json<RecognitionJob>(
                      `/recognition-jobs/${job.id}/cancel`,
                      "POST",
                    ),
                  );
                })
              }
            >
              Stop reading
            </button>
          )}
          <div className="reading-cost">
            <span>Estimated reading cost</span>
            <strong>US${Number(job.known_cost_usd).toFixed(4)}</strong>
            {Number(job.held_cost_usd) > 0 && (
              <span className="reading-important">
                + US${Number(job.held_cost_usd).toFixed(4)} awaiting
                confirmation
              </span>
            )}
          </div>
          <details className="reading-details">
            <summary>Reading details and budget</summary>
            <p>
              {job.progress.completed_pages} of {job.progress.page_count} pages
              examined. Examined pages can still contain unread answers.
            </p>
            <p>
              Reading limit: US${Number(job.spend_cap_usd).toFixed(2)}. Grading
              is charged separately.
            </p>
            {job.progress.flags.length > 0 && (
              <p>
                Pages to check:{" "}
                {[...new Set(job.progress.flags.map((f) => f.page))].join(", ")}
                .
              </p>
            )}
            <p>
              Draft answers have not been approved. Your final marks still need
              review.
            </p>
          </details>
        </>
      )}
      {error && (
        <p role="alert">
          Progress could not refresh: {error}. The reading job continues in the
          background.
        </p>
      )}
    </section>
  );
}
