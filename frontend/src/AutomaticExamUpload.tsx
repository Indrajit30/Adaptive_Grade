import { useEffect, useRef, useState } from "react";
import { api, key } from "./api";
import CodingInput from "./CodingInput";
import { selectBulkPapers, uploadBulkPapers } from "./bulkUpload";
import type { BulkPaper } from "./bulkUpload";
import type { CodeTests } from "./CodingInput";
import type { Assignment, AutomaticExam, Detail, PDFDocument } from "./api";

const active = (job: AutomaticExam) =>
  ["QUEUED", "READING", "GRADING"].includes(job.status);
const stage = (job: AutomaticExam) =>
  ({
    QUEUED: "Getting started",
    READING: "Reading the paper",
    GRADING: "Grading the exam",
    REVIEW_REQUIRED: "Graded — recheck suggested",
    READY_FOR_APPROVAL: "Graded",
    APPROVED: "Approved",
    EXPORTED: "Approved",
    FAILED: "Processing stopped",
  })[job.status] ?? job.status;

interface Props {
  detail: Detail;
  preparedDocument?: { id: string; pseudonym: string } | null;
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  refresh: () => Promise<void>;
  showGrades: (id: string) => Promise<void>;
}

export default function AutomaticExamUpload({
  detail,
  preparedDocument,
  busy,
  perform,
  refresh,
  showGrades,
}: Props) {
  const [file, setFile] = useState<File | null>(null);
  const [bulkPapers, setBulkPapers] = useState<BulkPaper[]>([]);
  const fileInput = useRef<HTMLInputElement>(null);
  const [document, setDocument] = useState<PDFDocument | null>(null);
  const [uploadKey, setUploadKey] = useState(key);
  const [jobKey, setJobKey] = useState(key);
  const [jobs, setJobs] = useState<AutomaticExam[]>([]);
  const [renaming, setRenaming] = useState<{
    id: string;
    name: string;
    revision: number;
  } | null>(null);
  const [renameError, setRenameError] = useState("");
  const startedJob = useRef<string | null>(null);
  const [paperLimit] = useState(
    String(
      Math.min(
        0.5,
        Number(detail.run_budget_limit_usd ?? detail.budget_limit_usd),
      ),
    ),
  );
  const [rubricFile, setRubricFile] = useState<File | null>(null);
  const [rubricKey, setRubricKey] = useState(key);
  const [rubricSource, setRubricSource] = useState<"pdf" | "paste">("pdf");
  const [rubricText, setRubricText] = useState("");
  const [totalMarks, setTotalMarks] = useState(
    detail.rubrics?.length ? String(Number(detail.max_points)) : "",
  );
  const [savedRubric, setSavedRubric] = useState(false);
  const [revision, setRevision] = useState(detail.revision ?? 1);
  const [paperType, setPaperType] = useState<
    "handwritten" | "text" | "coding" | ""
  >("");
  const [textSource, setTextSource] = useState<"pdf" | "paste">("pdf");
  const [answers, setAnswers] = useState("");
  const [codeAnswers, setCodeAnswers] = useState<Record<string, string>>({});
  const [codeTests, setCodeTests] = useState<CodeTests[]>([]);
  const [codeFilename, setCodeFilename] = useState("");
  const codingRubric = (detail.rubrics ?? [])
    .filter((r) => r.state === "APPROVED")
    .sort((a, b) => b.version_no - a.version_no)[0];
  const [gradingStyle, setGradingStyle] = useState<"normal" | "lenient">(
    "normal",
  );
  const [workingStage, setWorkingStage] = useState("");
  const approved = (detail.rubrics ?? []).some((r) => r.state === "APPROVED");
  const [label, setLabel] = useState(preparedDocument?.pseudonym ?? "");
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const saved = await api.json<AutomaticExam[]>(
          `/assignments/${detail.id}/automatic-exams`,
        );
        if (alive) {
          setJobs(saved);
          setError("");
          const finished = saved.find(
            (j) => j.id === startedJob.current && !active(j) && j.submission_id,
          );
          if (finished?.submission_id) {
            startedJob.current = null;
            await refresh();
            await showGrades(finished.submission_id);
          }
        }
      } catch {
        if (alive)
          setError(
            "Could not load progress. Your saved work is kept; try refreshing.",
          );
      }
    };
    void load();
    const timer = window.setInterval(() => void load(), 2000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [detail.id]);
  useEffect(() => {
    setDocument(null);
    setLabel(preparedDocument?.pseudonym ?? "");
    setJobKey(key());
  }, [preparedDocument?.id, preparedDocument?.pseudonym]);
  const existing =
    preparedDocument && jobs.find((j) => j.document_id === preparedDocument.id);
  const ready = approved || savedRubric;
  const paste = paperType === "text" && textSource === "paste";
  const canStart =
    !!(paperType === "coding"
      ? codingRubric && Object.values(codeAnswers).some((code) => code.trim())
      : preparedDocument ||
        (paste ? answers.trim() : file || bulkPapers.some((p) => !p.job))) &&
    ready &&
    !!(preparedDocument || paperType) &&
    Number(paperLimit) > 0;
  const resetSource = () => {
    setFile(null);
    setBulkPapers([]);
    setDocument(null);
    setUploadKey(key());
    setJobKey(key());
    if (fileInput.current) fileInput.current.value = "";
  };
  const assessmentName = detail.kind === "assignment" ? "assignment" : "exam";
  const defaultPaperName =
    paperType === "coding" && codeFilename
      ? codeFilename.slice(0, 80)
      : detail.kind === "exam" && file
        ? file.name.trim().slice(0, 80)
        : `Paper ${jobs.length + 1}`;
  return (
    <section className="automatic-exam-upload">
      {!ready ? (
        <form
          className="card rubric-setup"
          onSubmit={(event) => {
            event.preventDefault();
            void perform(async () => {
              setWorkingStage("Saving your rubric…");
              try {
                const updated = await api.json<Assignment>(
                  `/assignments/${detail.id}`,
                  "PATCH",
                  { expected_revision: revision, max_points: totalMarks },
                );
                setRevision(updated.revision ?? revision);
                const scheme = await api.uploadRubric(
                  `/assignments/${detail.id}/rubric-imports`,
                  rubricSource === "pdf"
                    ? rubricFile!
                    : new File([rubricText], "rubric.txt", {
                        type: "text/plain",
                      }),
                  rubricKey,
                );
                await api.json(
                  `/assignments/${detail.id}/use-uploaded-rubric`,
                  "POST",
                  { import_id: scheme.id, expected_max_points: totalMarks },
                );
                setSavedRubric(true);
                await refresh();
              } finally {
                setWorkingStage("");
              }
            });
          }}
        >
          <p className="eyebrow">STEP 1 OF 2</p>
          <h2>Set up your rubric</h2>
          <p>
            Save this once. It will be used for every paper in this{" "}
            {assessmentName}.
          </p>
          <label className="marks-field">
            Total marks
            <input
              type="number"
              required
              min="0.01"
              max="999999.99"
              step="0.01"
              value={totalMarks}
              disabled={busy}
              placeholder="e.g. 100"
              onChange={(e) => setTotalMarks(e.target.value)}
            />
          </label>
          <fieldset className="choice-fieldset">
            <legend>How would you like to add the rubric?</legend>
            <div className="choice-options">
              {(
                [
                  [
                    "pdf",
                    "Upload a PDF",
                    "Use your professor’s marking scheme.",
                  ],
                  [
                    "paste",
                    "Paste rubric",
                    "Copy and paste questions, answers and marks.",
                  ],
                ] as const
              ).map(([value, title, help]) => (
                <label
                  className={`choice-card ${rubricSource === value ? "selected" : ""}`}
                  key={value}
                >
                  <input
                    type="radio"
                    name="rubric-source"
                    value={value}
                    checked={rubricSource === value}
                    disabled={busy}
                    onChange={() => {
                      setRubricSource(value);
                      setRubricKey(key());
                    }}
                  />
                  <span>
                    <strong>{title}</strong>
                    <small>{help}</small>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          {rubricSource === "pdf" ? (
            <label className="upload-field">
              Rubric PDF
              <input
                type="file"
                accept=".pdf,application/pdf"
                disabled={busy}
                onChange={(e) => {
                  setRubricFile(e.target.files?.[0] ?? null);
                  setRubricKey(key());
                }}
              />
            </label>
          ) : (
            <label>
              Rubric text
              <textarea
                aria-label="Rubric text"
                required
                rows={9}
                value={rubricText}
                disabled={busy}
                placeholder="Q1) a 1 mark
Q2) b 1 mark
Q3) c 1 mark"
                onChange={(e) => {
                  setRubricText(e.target.value);
                  setRubricKey(key());
                }}
              />
              <details className="rubric-examples">
                <summary>Supported rubric examples</summary>
                <p>
                  Include each question number, its expected answer and marks.
                  Short answer key:
                </p>
                <pre>{"Q1) a 1 mark\nQ2) b 1 mark\nQ3) c 1 mark"}</pre>
                <p>For a detailed marking scheme:</p>
                <pre>
                  {
                    "Q1 (4 marks)\nCorrect method [2 marks]\nCorrect conclusion [2 marks]"
                  }
                </pre>
                <p>
                  The allocations must add up to the total marks you entered.
                </p>
              </details>
              <span className="fine-print">
                Include each question’s marks and the expected answers.
              </span>
            </label>
          )}
          <button
            disabled={
              busy ||
              !(Number(totalMarks) > 0) ||
              !(rubricSource === "pdf" ? rubricFile : rubricText.trim())
            }
          >
            {busy ? (
              <>
                <span className="loading-spinner" aria-hidden="true" />{" "}
                {workingStage || "Saving…"}
              </>
            ) : (
              "Save rubric and continue"
            )}
          </button>
        </form>
      ) : (
        <>
          <div className="setup-complete">
            <span aria-hidden="true">✓</span>
            <div>
              <strong>Rubric ready</strong>
              <p>
                {Number(detail.max_points || totalMarks)} total marks · Used for
                all papers in this {assessmentName}.
              </p>
            </div>
          </div>
          <form
            className="card intake"
            onSubmit={(event) => {
              event.preventDefault();
              void perform(async () => {
                setWorkingStage("Preparing your paper…");
                try {
                  if (
                    bulkPapers.length > 1 &&
                    !paste &&
                    paperType !== "coding" &&
                    !preparedDocument
                  ) {
                    setWorkingStage("Uploading papers…");
                    const completed = await uploadBulkPapers(
                      detail.id,
                      bulkPapers,
                      {
                        spend_cap_usd: paperLimit,
                        grading_style: gradingStyle,
                        model_profile:
                          paperType === "text" ? "typed-economy" : "auto",
                        ordered_pages: true,
                        ...(detail.visual_grading_supported
                          ? {
                              grading_strategy:
                                paperType === "handwritten"
                                  ? "ocr_assisted_visual"
                                  : "auto",
                            }
                          : {}),
                        allow_live: true,
                        content_authorized: true,
                      },
                      (paper) =>
                        setBulkPapers((rows) =>
                          rows.map((r) =>
                            r.jobKey === paper.jobKey ? paper : r,
                          ),
                        ),
                      (job) =>
                        setJobs((rows) => [
                          job,
                          ...rows.filter((r) => r.id !== job.id),
                        ]),
                    );
                    setBulkPapers(completed);
                    await refresh();
                    if (completed.every((paper) => paper.job)) {
                      resetSource();
                      if (detail.kind === "exam") setLabel("");
                    }
                    return;
                  }
                  if (paperType === "coding") {
                    const job = await api.json<AutomaticExam>(
                      `/assignments/${detail.id}/coding-papers`,
                      "POST",
                      {
                        language: "python",
                        rubric_version_id: codingRubric.id,
                        answers: codingRubric.rubric.questions.map((q) => ({
                          question_id: q.id,
                          code: codeAnswers[q.id] ?? "",
                        })),
                        tests: codeTests,
                        tests_authorized: codeTests.length > 0,
                        pseudonym: label.trim() || defaultPaperName,
                        idempotency_key: jobKey,
                        grading_style: gradingStyle,
                        spend_cap_usd: paperLimit,
                        allow_live: true,
                        content_authorized: true,
                      },
                    );
                    setJobs((rows) => [
                      job,
                      ...rows.filter((r) => r.id !== job.id),
                    ]);
                    startedJob.current = job.id;
                    setCodeAnswers({});
                    setCodeFilename("");
                    setLabel("");
                    resetSource();
                    await refresh();
                    if (!active(job) && job.submission_id) {
                      startedJob.current = null;
                      await showGrades(job.submission_id);
                    }
                    return;
                  }
                  let source = document;
                  if (!source) {
                    source = preparedDocument
                      ? await api.json<PDFDocument>(
                          `/documents/${preparedDocument.id}`,
                        )
                      : await api.uploadDocument(
                          `/assignments/${detail.id}/documents`,
                          paste
                            ? new File([answers], "answers.txt", {
                                type: "text/plain",
                              })
                            : file!,
                          uploadKey,
                        );
                    setDocument(source);
                  }
                  setWorkingStage("Starting grading…");
                  const job = await api.json<AutomaticExam>(
                    `/documents/${source.id}/automatic-exams`,
                    "POST",
                    {
                      idempotency_key: jobKey,
                      pseudonym: label.trim() || defaultPaperName,
                      spend_cap_usd: paperLimit,
                      grading_style: gradingStyle,
                      model_profile:
                        paperType === "text" ? "typed-economy" : "auto",
                      ordered_pages: !paste,
                      ...(detail.visual_grading_supported
                        ? {
                            grading_strategy: paste
                              ? "text_only"
                              : paperType === "handwritten"
                                ? "ocr_assisted_visual"
                                : "auto",
                          }
                        : {}),
                      allow_live: true,
                      content_authorized: true,
                    },
                  );
                  setJobs((rows) => [
                    job,
                    ...rows.filter((r) => r.id !== job.id),
                  ]);
                  startedJob.current = job.id;
                  resetSource();
                  if (detail.kind === "exam") setLabel("");
                  setAnswers("");
                  await refresh();
                  if (!active(job) && job.submission_id) {
                    startedJob.current = null;
                    await showGrades(job.submission_id);
                  }
                } finally {
                  setWorkingStage("");
                }
              });
            }}
          >
            <p className="eyebrow">STEP 2 OF 2</p>
            <h2>Add a paper</h2>
            {preparedDocument ? (
              <p className="alert">
                Saved paper ready: <strong>{preparedDocument.pseudonym}</strong>
                . Existing readings will be reused.
              </p>
            ) : (
              <>
                <fieldset className="choice-fieldset">
                  <legend>What kind of answers are on the paper?</legend>
                  <div className="choice-options paper-kind-options">
                    {(
                      [
                        [
                          "handwritten",
                          "Handwritten",
                          "Scanned or photographed answers.",
                        ],
                        [
                          "text",
                          "Typed text",
                          "A PDF or answers copied from Canvas.",
                        ],
                        [
                          "coding",
                          "Coding",
                          "Python source files or pasted code.",
                        ],
                      ] as const
                    ).map(([value, title, help]) => (
                      <label
                        className={`choice-card ${paperType === value ? "selected" : ""}`}
                        key={value}
                      >
                        <input
                          type="radio"
                          name="paper-type"
                          value={value}
                          checked={paperType === value}
                          disabled={busy}
                          onChange={() => {
                            setPaperType(value);
                            resetSource();
                          }}
                        />
                        <span>
                          <strong>{title}</strong>
                          <small>{help}</small>
                        </span>
                      </label>
                    ))}
                  </div>
                </fieldset>
                {paperType === "coding" && (
                  <CodingInput
                    assignmentId={detail.id}
                    rubricId={codingRubric?.id ?? ""}
                    questions={codingRubric?.rubric?.questions ?? []}
                    answers={codeAnswers}
                    onAnswer={(questionId, code) =>
                      setCodeAnswers((current) => ({
                        ...current,
                        [questionId]: code,
                      }))
                    }
                    tests={codeTests}
                    onTests={setCodeTests}
                    onFilename={setCodeFilename}
                    disabled={busy}
                  />
                )}
                {paperType === "text" && (
                  <fieldset className="choice-fieldset compact-choices">
                    <legend>Add typed answers</legend>
                    <div className="choice-options">
                      {(
                        [
                          ["pdf", "Upload a PDF"],
                          ["paste", "Paste answers"],
                        ] as const
                      ).map(([value, title]) => (
                        <label
                          className={`choice-card ${textSource === value ? "selected" : ""}`}
                          key={value}
                        >
                          <input
                            type="radio"
                            name="text-source"
                            checked={textSource === value}
                            disabled={busy}
                            onChange={() => {
                              setTextSource(value);
                              resetSource();
                            }}
                          />
                          <span>
                            <strong>{title}</strong>
                          </span>
                        </label>
                      ))}
                    </div>
                  </fieldset>
                )}
                {paperType &&
                  paperType !== "coding" &&
                  (paste ? (
                    <label>
                      Student’s answers
                      <textarea
                        aria-label="Student’s answers"
                        required
                        rows={10}
                        maxLength={100000}
                        disabled={busy}
                        value={answers}
                        placeholder="Q1
Student’s answer…

Q2
Student’s answer…"
                        onChange={(e) => {
                          setAnswers(e.target.value);
                          resetSource();
                        }}
                      />
                      <span className="fine-print">
                        Put the rubric’s question number above each answer, for
                        example Q1, Q2.
                      </span>
                    </label>
                  ) : (
                    <label className="upload-field">
                      {paperType === "handwritten"
                        ? "Handwritten paper PDF"
                        : "Typed paper PDF"}
                      <input
                        ref={fileInput}
                        type="file"
                        accept=".pdf,application/pdf"
                        aria-label={
                          paperType === "handwritten"
                            ? "Handwritten paper PDF"
                            : "Typed paper PDF"
                        }
                        multiple
                        disabled={busy}
                        onChange={(e) => {
                          const files = Array.from(e.target.files ?? []);
                          try {
                            const selected = selectBulkPapers(
                              files,
                              detail.max_upload_bytes ?? 20 * 1024 * 1024,
                              detail.intake_max_batch_bytes ??
                                200 * 1024 * 1024,
                            );
                            setFile(files.length === 1 ? files[0] : null);
                            setBulkPapers(files.length > 1 ? selected : []);
                            setError("");
                          } catch (error) {
                            setFile(null);
                            setBulkPapers([]);
                            setError(
                              error instanceof Error
                                ? error.message
                                : "Could not select files.",
                            );
                          }
                          setDocument(null);
                          setUploadKey(key());
                          setJobKey(key());
                        }}
                      />
                      <span className="fine-print">
                        Select one or more PDFs. Each PDF is a separate
                        student’s paper.
                      </span>
                    </label>
                  ))}
              </>
            )}
            {bulkPapers.length > 1 && (
              <div aria-label="Selected PDFs" aria-live="polite">
                <strong>
                  {bulkPapers.filter((p) => p.job).length} of{" "}
                  {bulkPapers.length} papers queued
                </strong>
                <ul className="bulk-file-list">
                  {bulkPapers.map((paper) => (
                    <li
                      key={paper.jobKey}
                      className={
                        paper.state === "error" ? "bulk-file-error" : ""
                      }
                    >
                      {paper.file.name} ·{" "}
                      {paper.state === "ready"
                        ? "Ready to upload"
                        : paper.state === "uploading"
                          ? "Uploading…"
                          : paper.state === "queued"
                            ? "Queued for grading"
                            : paper.error}
                    </li>
                  ))}
                </ul>
                <p className="fine-print">
                  Keep this page open until uploads finish. Queued papers
                  continue grading in the background.
                </p>
              </div>
            )}
            {(paperType || preparedDocument) && (
              <>
                <fieldset className="choice-fieldset">
                  <legend>Grading style</legend>
                  <div className="choice-options">
                    {(
                      [
                        [
                          "normal",
                          "Normal",
                          "Follow the rubric’s stated marks and partial-credit rules.",
                        ],
                        [
                          "lenient",
                          "Lenient",
                          "Give partial credit for sensible methods and demonstrated understanding.",
                        ],
                      ] as const
                    ).map(([value, title, help]) => (
                      <label
                        className={`choice-card ${gradingStyle === value ? "selected" : ""}`}
                        key={value}
                      >
                        <input
                          type="radio"
                          name="grading-style"
                          checked={gradingStyle === value}
                          disabled={busy || bulkPapers.some((p) => p.options)}
                          onChange={() => {
                            setGradingStyle(value);
                            setJobKey(key());
                          }}
                        />
                        <span>
                          <strong>{title}</strong>
                          <small>{help}</small>
                        </span>
                      </label>
                    ))}
                  </div>
                </fieldset>
                {bulkPapers.length < 2 && (
                  <details className="paper-options">
                    <summary>Paper name</summary>
                    <label>
                      Paper label (optional)
                      <input
                        value={label}
                        maxLength={80}
                        disabled={busy}
                        placeholder={
                          paperType === "coding" && codeFilename
                            ? codeFilename.slice(0, 80)
                            : detail.kind === "exam" && file
                              ? defaultPaperName
                              : "e.g. Student 01"
                        }
                        onChange={(e) => setLabel(e.target.value)}
                      />
                    </label>
                  </details>
                )}
                {existing ? (
                  <p className="muted">
                    This paper is already in the list below. Its saved progress
                    is reused.
                  </p>
                ) : (
                  <button disabled={busy || !canStart}>
                    {busy ? (
                      <>
                        <span className="loading-spinner" aria-hidden="true" />{" "}
                        {workingStage || "Working…"}
                      </>
                    ) : bulkPapers.length > 1 ? (
                      bulkPapers.some((p) => p.state === "error") ? (
                        "Retry remaining uploads"
                      ) : (
                        `Grade ${bulkPapers.length} papers`
                      )
                    ) : (
                      `Grade ${assessmentName}`
                    )}
                  </button>
                )}
              </>
            )}
          </form>
        </>
      )}
      {error && (
        <p className="alert" role="alert">
          {error}
        </p>
      )}
      {jobs.length > 0 && (
        <div
          className="automatic-exam-list"
          aria-label="Automatic exam progress"
        >
          <h3>Your papers</h3>
          {jobs.map((job) => (
            <article
              className={`card automatic-exam-row automatic-exam-row--${job.status === "FAILED" ? "failed" : job.status === "REVIEW_REQUIRED" ? "help" : active(job) ? "active" : "ready"}`}
              key={job.id}
            >
              <div>
                {renaming?.id === job.id ? (
                  <form
                    className="paper-rename"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void perform(async () => {
                        try {
                          const updated = await api.json<AutomaticExam>(
                            `/automatic-exams/${job.id}/label`,
                            "PATCH",
                            {
                              name: renaming.name.trim(),
                              expected_revision: renaming.revision,
                            },
                          );
                          setJobs((rows) =>
                            rows.map((row) =>
                              row.id === job.id ? updated : row,
                            ),
                          );
                          setRenaming(null);
                          setRenameError("");
                          await refresh();
                        } catch (error) {
                          setRenameError(
                            error instanceof Error
                              ? error.message
                              : "Could not rename this paper.",
                          );
                        }
                      });
                    }}
                  >
                    <label className="sr-only" htmlFor={`paper-name-${job.id}`}>
                      Paper name
                    </label>
                    <input
                      id={`paper-name-${job.id}`}
                      autoFocus
                      value={renaming.name}
                      maxLength={80}
                      required
                      disabled={busy}
                      onChange={(event) =>
                        setRenaming({ ...renaming, name: event.target.value })
                      }
                    />
                    <button disabled={busy || !renaming.name.trim()}>
                      Save
                    </button>
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy}
                      onClick={() => {
                        setRenaming(null);
                        setRenameError("");
                      }}
                    >
                      Cancel
                    </button>
                    {renameError && <span role="alert">{renameError}</span>}
                  </form>
                ) : (
                  <div className="paper-name-row">
                    <h4>{job.pseudonym}</h4>
                    <button
                      type="button"
                      className="paper-rename-trigger"
                      aria-label={`Rename ${job.pseudonym}`}
                      disabled={busy}
                      onClick={() => {
                        setRenaming({
                          id: job.id,
                          name: job.pseudonym,
                          revision: job.label_revision ?? 0,
                        });
                        setRenameError("");
                      }}
                    >
                      Rename
                    </button>
                  </div>
                )}
                <strong role="status">
                  {active(job) && (
                    <span className="loading-spinner" aria-hidden="true" />
                  )}
                  {stage(job)}
                  {!active(job) && (
                    <span className="paper-list-marks">
                      {job.total != null && job.max_points
                        ? ` · ${Number(job.total)} / ${Number(job.max_points)}`
                        : job.provisional_points != null
                          ? ` · ${Number(job.provisional_points)} marks so far`
                          : " · Not graded"}
                    </span>
                  )}
                </strong>
              </div>
              {job.submission_id && !active(job) && (
                <button
                  className="secondary"
                  disabled={busy}
                  onClick={() =>
                    void perform(async () => {
                      await refresh();
                      await showGrades(job.submission_id!);
                    })
                  }
                >
                  {job.status === "REVIEW_REQUIRED" ? "Review" : "Open results"}
                </button>
              )}
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
