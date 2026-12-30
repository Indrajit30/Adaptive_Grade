import { useEffect, useState } from "react";
import { api, key, readable } from "./api";
import type { Answer, Detail, Fixtures, Run, Status } from "./api";
import PDFSubmission from "./PDFSubmission";
import BatchPDFUpload from "./BatchPDFUpload";
import GradingProgress from "./GradingProgress";
import AutomaticExamUpload from "./AutomaticExamUpload";
import {
  canGrade,
  canResumeGrading,
  needsReview,
  isApproved,
  statusLabel,
  statusTone,
} from "./workflow";

interface Props {
  preparedDocument?: { id: string; pseudonym: string } | null;
  detail: Detail;
  sample: Fixtures["submission"];
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  refresh: () => Promise<void>;
  showGrades: (identifier: string) => Promise<void>;
  onRun: (job: Run & { submission_ids: string[] }) => Promise<void>;
}

export default function Submissions({
  preparedDocument,
  detail,
  sample,
  busy,
  perform,
  refresh,
  showGrades,
  onRun,
}: Props) {
  const approved = detail.rubrics.find((v) => v.state === "APPROVED");
  const [pseudonym, setPseudonym] = useState("");
  const [answers, setAnswers] = useState<Answer[]>([]);
  const [uploadKey, setUploadKey] = useState(key);
  const [runKey, setRunKey] = useState(key);
  const [trackedRun, setTrackedRun] = useState("");
  const [trackingRequest, setTrackingRequest] = useState(0);
  const [selected, setSelected] = useState<string[]>([]);
  const [resumeDocument, setResumeDocument] = useState<{
    id: string;
    pseudonym: string;
  } | null>(null);
  const [inputMode, setInputMode] = useState(
    detail.automatic_grading_supported ? "pdf" : "",
  );
  const [manualExpanded, setManualExpanded] = useState(false);
  useEffect(() => {
    if (preparedDocument) {
      setResumeDocument({
        id: preparedDocument.id,
        pseudonym: preparedDocument.pseudonym,
      });
      setInputMode("pdf");
    }
  }, [preparedDocument?.id, preparedDocument?.pseudonym]);
  const [savedPseudonym, setSavedPseudonym] = useState("");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [provider, setProvider] = useState(
    detail.live_grading_enabled ? "openai" : "fake",
  );
  const [allowLive, setAllowLive] = useState(false);
  const [contentAuthorized, setContentAuthorized] = useState(false);
  useEffect(() => {
    setProvider(detail.live_grading_enabled ? "openai" : "fake");
    setAllowLive(false);
    setContentAuthorized(false);
  }, [detail.id, detail.live_grading_enabled]);
  useEffect(() => {
    setAnswers(
      (approved?.rubric.questions ?? []).map((q) => ({
        question_id: q.id,
        status: "blank",
        text: "",
      })),
    );
  }, [approved?.id]);

  useEffect(() => {
    setSelected((rows) =>
      rows.filter((id) =>
        detail.submissions.some((s) => s.id === id && canGrade(s)),
      ),
    );
  }, [detail.submissions]);
  const selectedRows = detail.submissions.filter(
    (s) => selected.includes(s.id) && canGrade(s),
  );
  const selectedRubric = detail.submissions.find(
    (s) => s.id === selected[0],
  )?.rubric_version_id;
  const visible = detail.submissions.filter((s) => {
    const statusMatches =
      statusFilter === "all" ||
      (statusFilter === "ready" && (canGrade(s) || canResumeGrading(s))) ||
      (statusFilter === "review" && needsReview(s)) ||
      (statusFilter === "approved" && isApproved(s)) ||
      (statusFilter === "failed" && s.status === "FAILED") ||
      (statusFilter === "processing" && s.status === "GRADING");
    return (
      statusMatches &&
      s.pseudonym.toLowerCase().includes(search.trim().toLowerCase())
    );
  });
  const readyVisible = visible.filter(canGrade);
  const bulkRubric = selectedRubric ?? readyVisible[0]?.rubric_version_id;
  const selectable = readyVisible.filter(
    (s) => s.rubric_version_id === bulkRubric,
  );

  const editAnswer = (index: number, patch: Partial<Answer>) => {
    setSavedPseudonym("");
    setUploadKey(key());
    setAnswers((rows) =>
      rows.map((row, i) => (i === index ? { ...row, ...patch } : row)),
    );
  };
  return (
    <section>
      <div className="section-heading">
        <div>
          <h2>Submissions</h2>
          <p className="muted">
            {detail.automatic_grading_supported
              ? "Upload a paper for automatic reading and grading. Only flagged problems need your attention."
              : "Choose how to add answers, then select confirmed papers in the list below to grade."}
          </p>
        </div>
      </div>
      <nav className="input-methods" aria-label="Submission input method">
        <button
          className="secondary"
          aria-pressed={inputMode === "paste"}
          disabled={busy}
          onClick={() => setInputMode("paste")}
        >
          <strong>Paste Answers</strong>
          <span>Copy answers from Canvas or a lockdown browser.</span>
        </button>
        <button
          className="secondary"
          aria-pressed={inputMode === "pdf"}
          disabled={busy}
          onClick={() => {
            setResumeDocument(null);
            setInputMode("pdf");
          }}
        >
          <strong>PDF, image or DOCX</strong>
          <span>
            {detail.automatic_grading_supported
              ? "AI reads, maps and grades your paper automatically."
              : "Upload PDF, JPG, PNG or one DOCX and check its answer mappings."}
          </span>
        </button>
        {detail.batch_intake_supported && (
          <button
            className="secondary"
            aria-pressed={inputMode === "batch"}
            disabled={busy}
            onClick={() => setInputMode("batch")}
          >
            <strong>Multiple PDFs</strong>
            <span>Upload a separate PDF for each student.</span>
          </button>
        )}
      </nav>
      {!approved ? (
        <div className="alert">
          Open the Rubric tab and approve a version before adding submissions.
        </div>
      ) : !inputMode ? (
        <p className="muted">
          Choose how you want to add your students’ answers.
        </p>
      ) : inputMode === "batch" ? (
        <BatchPDFUpload
          key={detail.id}
          assignmentId={detail.id}
          rubricId={approved.id}
          maxFileBytes={detail.max_upload_bytes ?? 20 * 1024 * 1024}
          maxBatchBytes={detail.intake_max_batch_bytes ?? 200 * 1024 * 1024}
          busy={busy}
          openMapping={(id, name) => {
            setResumeDocument({ id, pseudonym: name });
            setInputMode("pdf");
          }}
          showGrades={(id) => void perform(() => showGrades(id))}
        />
      ) : inputMode === "pdf" ? (
        detail.automatic_grading_supported ? (
          <>
            <AutomaticExamUpload
              detail={detail}
              preparedDocument={resumeDocument}
              busy={busy}
              perform={perform}
              refresh={refresh}
              showGrades={showGrades}
            />
            <details
              className="manual-upload-options"
              onToggle={(e) => setManualExpanded(e.currentTarget.open)}
            >
              <summary>Manual mapping and page adjustments (optional)</summary>
              {manualExpanded && (
                <PDFSubmission
                  assignmentId={detail.id}
                  initialDocumentId={resumeDocument?.id}
                  initialPseudonym={resumeDocument?.pseudonym}
                  busy={busy}
                  perform={perform}
                  refresh={refresh}
                />
              )}
            </details>
          </>
        ) : (
          <PDFSubmission
            assignmentId={detail.id}
            initialDocumentId={resumeDocument?.id}
            initialPseudonym={resumeDocument?.pseudonym}
            busy={busy}
            perform={perform}
            refresh={refresh}
          />
        )
      ) : (
        <details open={detail.submissions.length === 0} className="card intake">
          <summary>Add a typed submission</summary>
          <p className="muted">
            Paste each response below. Entering text marks it as answered; use
            the status menu for blank, missing or unclear work.
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void perform(async () => {
                await api.json(
                  `/assignments/${detail.id}/submissions`,
                  "POST",
                  { pseudonym, answers, idempotency_key: uploadKey },
                );
                await refresh();
                setSavedPseudonym(pseudonym);
              });
            }}
          >
            <div className="row wrap">
              <label>
                Student label
                <input
                  required
                  maxLength={80}
                  value={pseudonym}
                  disabled={busy}
                  onChange={(e) => {
                    setSavedPseudonym("");
                    setPseudonym(e.target.value);
                    setUploadKey(key());
                  }}
                  placeholder="e.g. demo-001"
                />
              </label>
              <details className="testing-tools">
                <summary>Testing tools</summary>
                <button
                  type="button"
                  className="secondary"
                  disabled={busy}
                  onClick={() => {
                    setSavedPseudonym("");
                    setPseudonym(sample.pseudonym);
                    setAnswers(structuredClone(sample.answers));
                    setUploadKey(key());
                  }}
                >
                  Use synthetic sample
                </button>
                <label className="file-label">
                  Import submission JSON
                  <input
                    type="file"
                    accept=".json,application/json"
                    disabled={busy}
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (file)
                        void perform(async () => {
                          const data = JSON.parse(await file.text());
                          if (
                            typeof data.pseudonym !== "string" ||
                            !Array.isArray(data.answers)
                          )
                            throw new Error(
                              "Submission JSON needs a pseudonym and answers array.",
                            );
                          setSavedPseudonym("");
                          setPseudonym(data.pseudonym);
                          setAnswers(data.answers);
                          setUploadKey(key());
                        });
                    }}
                  />
                </label>
              </details>
            </div>
            <div className="answer-grid">
              {answers.map((answer, i) => (
                <div
                  className="answer-field"
                  key={`${i}-${answer.question_id}`}
                >
                  <div className="row">
                    <strong>{answer.question_id}</strong>
                    <label className="inline">
                      Answer status
                      <select
                        aria-label={`${answer.question_id} answer status`}
                        value={answer.status}
                        disabled={busy}
                        onChange={(e) =>
                          editAnswer(i, {
                            status: e.target.value as Status,
                            ...(e.target.value === "blank" ||
                            e.target.value === "missing"
                              ? { text: "" }
                              : {}),
                          })
                        }
                      >
                        {[
                          "answered",
                          "blank",
                          "missing",
                          "ambiguous",
                          "illegible",
                          "crossed_out",
                        ].map((s) => (
                          <option key={s} value={s}>
                            {readable(s)}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <label>
                    {answer.question_id} answer
                    <textarea
                      rows={3}
                      value={answer.text}
                      disabled={busy}
                      placeholder="Paste this question's answer here…"
                      onChange={(e) => {
                        const text = e.target.value;
                        const ordinary = [
                          "blank",
                          "missing",
                          "answered",
                        ].includes(answer.status);
                        editAnswer(i, {
                          text,
                          ...(ordinary
                            ? { status: text.trim() ? "answered" : "blank" }
                            : {}),
                        });
                      }}
                    />
                  </label>
                </div>
              ))}
            </div>
            <button disabled={busy || !pseudonym.trim()}>Add submission</button>
          </form>
        </details>
      )}
      {savedPseudonym && (
        <div className="alert success" role="status">
          Answers saved for {savedPseudonym}. Select this paper in the paper
          list below to grade it.
        </div>
      )}
      {detail.background_grading_supported &&
        (!detail.automatic_grading_supported ||
          inputMode !== "pdf" ||
          manualExpanded) && (
          <GradingProgress
            assignmentId={detail.id}
            initialRunId={trackedRun}
            selectionRequest={trackingRequest}
            busy={busy}
            refreshSubmissions={refresh}
            openResults={(id) => void perform(() => showGrades(id))}
            onComplete={(id) => void perform(() => showGrades(id))}
          />
        )}
      {detail.submissions.length > 0 &&
        (!detail.automatic_grading_supported ||
          inputMode !== "pdf" ||
          manualExpanded) && (
          <>
            <div className="section-heading queue-heading">
              <div>
                <h3>Student papers</h3>
                <p className="muted">
                  {detail.submissions.length} confirmed ·{" "}
                  {
                    detail.submissions.filter(
                      (s) => canGrade(s) || canResumeGrading(s),
                    ).length
                  }{" "}
                  ready to grade or retry ·{" "}
                  {detail.submissions.filter(needsReview).length} to review
                </p>
              </div>
            </div>
            {detail.submissions.length > 0 && (
              <div className="queue-filters">
                <label>
                  Find a student
                  <input
                    type="search"
                    placeholder="Search student labels"
                    value={search}
                    disabled={busy}
                    onChange={(e) => setSearch(e.target.value)}
                  />
                </label>
                <label>
                  Paper status
                  <select
                    value={statusFilter}
                    disabled={busy}
                    onChange={(e) => setStatusFilter(e.target.value)}
                  >
                    <option value="all">All statuses</option>
                    <option value="ready">Ready to grade / retry</option>
                    <option value="review">Need review / approval</option>
                    <option value="approved">Approved / exported</option>
                    <option value="failed">Failed only</option>
                    <option value="processing">Grading in progress</option>
                  </select>
                </label>
                <button
                  className="secondary"
                  disabled={busy}
                  onClick={() => void perform(refresh)}
                >
                  Refresh list
                </button>
              </div>
            )}
            <details className="card grading-controls">
              <summary>Grading options</summary>
              <label>
                Grading mode
                <select
                  value={provider}
                  disabled={busy}
                  onChange={(e) => {
                    setProvider(e.target.value);
                    setAllowLive(false);
                    setContentAuthorized(false);
                    setRunKey(key());
                  }}
                >
                  <option value="fake">Practice grading — no charge</option>
                  <option
                    value="openai"
                    disabled={!detail.live_grading_enabled}
                  >
                    AI grading
                    {detail.live_grading_enabled ? "" : " · disabled"}
                  </option>
                </select>
              </label>
              {provider === "openai" && (
                <>
                  <p className="fine-print">
                    Uses approved question text or a question included in your
                    marking scheme. Maths questions also need an approved
                    reference answer. Proposed marks always require human
                    review.
                  </p>
                  <label className="checkbox-label">
                    <input
                      type="checkbox"
                      checked={allowLive}
                      disabled={busy}
                      onChange={(e) => {
                        setAllowLive(e.target.checked);
                        setRunKey(key());
                      }}
                    />
                    I authorize paid AI grading for these papers, up to the
                    spending limit.
                  </label>
                  <label className="checkbox-label">
                    <input
                      type="checkbox"
                      checked={contentAuthorized}
                      disabled={busy}
                      onChange={(e) => {
                        setContentAuthorized(e.target.checked);
                        setRunKey(key());
                      }}
                    />
                    This material is synthetic, or I am authorized to send it to
                    the AI service.
                  </label>
                </>
              )}
            </details>
            <div className="selection-bar">
              <div className="selection-actions">
                <button
                  className="secondary"
                  disabled={busy || !selectable.length}
                  onClick={() => {
                    setSelected((rows) => [
                      ...new Set([...rows, ...selectable.map((s) => s.id)]),
                    ]);
                    setRunKey(key());
                  }}
                >
                  Select ready papers
                </button>
                <button
                  className="text-button"
                  disabled={busy || !selectedRows.length}
                  onClick={() => {
                    setSelected([]);
                    setRunKey(key());
                  }}
                >
                  Clear selection
                </button>
                <span className="muted">
                  {selectedRows.length} selected
                  {selectedRows.some((s) => !visible.some((v) => v.id === s.id))
                    ? " (includes hidden papers)"
                    : ""}
                </span>
              </div>
              <button
                disabled={
                  busy ||
                  selectedRows.length === 0 ||
                  (provider === "openai" &&
                    (!detail.live_grading_enabled ||
                      !allowLive ||
                      !contentAuthorized))
                }
                onClick={() =>
                  void perform(async () => {
                    const first = selectedRows[0];
                    if (!first) return;
                    const job = await api.json<
                      Run & { submission_ids: string[] }
                    >(`/assignments/${detail.id}/runs`, "POST", {
                      rubric_version_id: first.rubric_version_id,
                      submission_ids: selectedRows.map((s) => s.id),
                      idempotency_key: runKey,
                      spend_cap_usd:
                        detail.run_budget_limit_usd ?? detail.budget_limit_usd,
                      provider,
                      ...(provider === "fake" &&
                      detail.background_grading_supported
                        ? { execution_mode: "background" }
                        : {}),
                      allow_live: allowLive,
                      content_authorized: contentAuthorized,
                    });
                    setSelected([]);
                    if (job.mode === "background_offline") {
                      setTrackedRun(job.id);
                      setTrackingRequest((n) => n + 1);
                    }
                    await onRun(job);
                  })
                }
              >
                Grade selected ({selectedRows.length})
              </button>
            </div>
            {selectedRows.length > 0 && (
              <p className="fine-print selection-hint">
                Selected papers share one approved rubric version. Grade papers
                from another version in a separate selection.
              </p>
            )}
            {detail.submissions.length && visible.length ? (
              <div className="card table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Select</th>
                      <th>Student</th>
                      <th>Status</th>
                      <th>Results</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visible.map((s) => (
                      <tr
                        key={s.id}
                        className={`paper-row paper-${statusTone(s.status)}`}
                      >
                        <td>
                          <input
                            type="checkbox"
                            aria-label={`Select ${s.pseudonym}`}
                            checked={selected.includes(s.id)}
                            disabled={
                              busy ||
                              !canGrade(s) ||
                              (!!selectedRubric &&
                                selectedRubric !== s.rubric_version_id)
                            }
                            onChange={(e) => {
                              setSelected((rows) =>
                                e.target.checked
                                  ? [...rows, s.id]
                                  : rows.filter((id) => id !== s.id),
                              );
                              setRunKey(key());
                            }}
                          />
                        </td>
                        <td>
                          <strong>{s.pseudonym}</strong>
                        </td>
                        <td>
                          <span
                            className={`badge status-${statusTone(s.status)}`}
                          >
                            {statusLabel(s.status)}
                          </span>
                          {canGrade(s) &&
                            selectedRubric &&
                            selectedRubric !== s.rubric_version_id && (
                              <small className="selection-explanation">
                                Uses a different rubric version
                              </small>
                            )}
                        </td>
                        <td>
                          {canResumeGrading(s) && (
                            <button
                              className="secondary"
                              disabled={busy}
                              onClick={() => {
                                setTrackedRun(s.grading_run_id!);
                                setTrackingRequest((n) => n + 1);
                              }}
                            >
                              Resume grading
                            </button>
                          )}
                          <button
                            className="text-button"
                            disabled={busy || s.status === "READY"}
                            onClick={() => void perform(() => showGrades(s.id))}
                          >
                            View results
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="empty small">
                {detail.submissions.length ? (
                  <>
                    <h3>No matching submissions</h3>
                    <p>Try another pseudonym or show all statuses.</p>
                    <button
                      className="secondary"
                      disabled={busy}
                      onClick={() => {
                        setSearch("");
                        setStatusFilter("all");
                      }}
                    >
                      Clear filters
                    </button>
                  </>
                ) : (
                  <>
                    <h3>Your papers will appear here</h3>
                    <p>
                      Add answers above. Documents join this list after you
                      confirm their page reviews and question mappings.
                    </p>
                  </>
                )}
              </div>
            )}
            <p className="fine-print">
              {provider === "fake"
                ? "Practice mode: written-answer marks are examples. Configured number and choice checks still run normally."
                : "AI marks are suggestions. Review them before approving results."}
            </p>
          </>
        )}
    </section>
  );
}
