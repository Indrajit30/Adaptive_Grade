import { useEffect, useRef, useState } from "react";
import { api, key } from "./api";
import type { Grades, QuestionGrade, Run } from "./api";

interface Props {
  grades: Grades;
  question: QuestionGrade;
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  onChange: (grades: Grades) => Promise<void>;
}
export default function VisualReview({
  grades,
  question,
  busy,
  perform,
  onChange,
}: Props) {
  const [runId, setRunId] = useState(
    grades.status === "GRADING" ? (grades.run_id ?? "") : "",
  );
  const [message, setMessage] = useState("");
  const [criterion, setCriterion] = useState("");
  const [text, setText] = useState("");
  const [kind, setKind] = useState("recognition");
  const [targetPart, setTargetPart] = useState("");
  const [unreadable, setUnreadable] = useState(false);
  const [page, setPage] = useState(
    String(question.source?.references?.[0]?.page ?? 1),
  );
  const [authorized, setAuthorized] = useState(false);
  const [token, setToken] = useState(key);
  const started = useRef(Date.now());
  useEffect(() => {
    setCriterion("");
    setTargetPart("");
    setKind("recognition");
    setText("");
    setUnreadable(false);
    setToken(key());
    setAuthorized(false);
    setMessage("");
    started.current = Date.now();
  }, [grades.id, question.question_id]);
  useEffect(() => {
    if (!runId) return;
    let live = true;
    const check = async () => {
      try {
        const run = await api.json<Run>(`/runs/${runId}`);
        if (live && ["COMPLETED", "FAILED"].includes(run.status)) {
          setRunId("");
          await onChange(
            await api.json<Grades>(`/submissions/${grades.id}/grades`),
          );
          if (run.status === "FAILED")
            setMessage(
              "Regrading stopped. Earlier marks and your correction are saved.",
            );
        }
      } catch {
        if (live)
          setMessage(
            "Could not load regrading progress. Your saved work is kept.",
          );
      }
    };
    void check();
    const timer = window.setInterval(() => void check(), 1500);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [runId, grades.id, onChange]);
  const selected = question.criteria.find((c) => c.id === criterion);
  const uncertain = question.criteria.filter(
    (c) => c.points === null || c.assessment?.requires_review,
  );
  const contextBlocked = question.criteria.some(
    (c) => c.points === null && c.reason === "VISUAL_CONTEXT_LIMIT",
  );
  const locked =
    busy ||
    !!runId ||
    ["GRADING", "APPROVED", "EXPORTED"].includes(grades.status);
  const startImages = () =>
    void perform(async () => {
      const run = await api.json<Run>(
        `/assignments/${grades.assignment_id}/runs`,
        "POST",
        {
          execution_mode: "visual_background",
          grading_strategy: "ocr_assisted_visual",
          provider: "openai",
          rubric_version_id: grades.rubric_version_id,
          submission_ids: [grades.id],
          question_ids: [question.question_id],
          idempotency_key: token,
          spend_cap_usd: "0.10",
          allow_live: true,
          content_authorized: true,
          force_reprocess: true,
        },
      );
      setRunId(run.id);
      setMessage(
        "Grading the original images. Other questions stay unchanged.",
      );
      setToken(key());
    });
  return (
    <section className="visual-review">
      {question.approved_context && (
        <details>
          <summary>Approved marking scheme</summary>
          <p>{question.approved_context.prompt}</p>
          <pre className="rubric-reference">
            {question.approved_context.reference_answer ||
              JSON.stringify(question.approved_context.expected ?? {})}
          </pre>
        </details>
      )}
      {question.grading_strategy?.includes("visual") ? (
        <>
          <p className="fine-print">
            These are image-based proposals. The saved transcription is
            supporting information.
          </p>
          {contextBlocked && (
            <div className="alert warning" role="status">
              <strong>Grading stopped before reading this question</strong>
              <p>
                The app selected too many pages for this question. This is a
                page-matching problem, not a problem with the handwriting. No
                marks were awarded or deducted for these unprocessed parts.
              </p>
            </div>
          )}
          {question.criteria
            .filter(
              (c) => c.reason !== "VISUAL_CONTEXT_LIMIT" || c.points !== null,
            )
            .map((c) => (
              <article
                key={c.id}
                className={`visual-criterion ${c.assessment?.requires_review || c.points === null ? "visual-criterion--help" : "visual-criterion--ready"}`}
              >
                <h4>
                  {c.assessment?.subquestion_id ?? question.question_id} ·{" "}
                  {c.description ?? c.id}
                </h4>
                <strong>
                  {c.points === null
                    ? c.reason === "VISUAL_CONTEXT_LIMIT"
                      ? "Not graded yet"
                      : "Unresolved"
                    : `${c.points} / ${c.maximum_marks ?? "?"}`}
                </strong>
                {c.reason !== "VISUAL_CONTEXT_LIMIT" && <p>{c.reason}</p>}
                {c.assessment && c.reason !== "VISUAL_CONTEXT_LIMIT" && (
                  <>
                    <p>
                      <b>Observed answer:</b>{" "}
                      {c.assessment.observed_answer || "Not reliably read"}
                    </p>
                    {c.assessment.requires_review && (
                      <p className="review-reason">
                        {c.evaluation_status === "unprocessed"
                          ? "This part has not been assessed. Check the processing or spending limit message before correcting its reading."
                          : c.assessment.recognition !== "resolved"
                            ? "Check what was written."
                            : c.assessment.structure !== "resolved"
                              ? "Check which answer area belongs to this part."
                              : "Check how the marking scheme applies."}
                      </p>
                    )}
                    {c.evidence.find((e) => e.source_image_id) && (
                      <details>
                        <summary>Original answer crop</summary>
                        <img
                          className="visual-evidence-image"
                          alt={`Original answer evidence for ${c.description ?? c.id}`}
                          src={`/api/v1/source-images/${c.evidence.find((e) => e.source_image_id)!.source_image_id}`}
                        />
                      </details>
                    )}
                  </>
                )}
              </article>
            ))}
        </>
      ) : (
        <div className="alert warning">
          <strong>Try the original images directly</strong>
          <p>
            A poor transcription does not mean the answer cannot be graded. AI
            can inspect the original writing and assess each criterion
            separately.
          </p>
        </div>
      )}
      {question.review && (
        <details
          className="source-correction"
          open={uncertain.some(
            (c) =>
              c.assessment &&
              (c.assessment.recognition === "uncertain" ||
                c.assessment.structure === "uncertain"),
          )}
        >
          <summary>Correct a reading or answer location</summary>
          <label>
            Question part
            <select
              value={criterion}
              disabled={locked}
              onChange={(e) => {
                setCriterion(e.target.value);
                setText("");
                setUnreadable(false);
                setToken(key());
              }}
            >
              <option value="">Choose the affected part</option>
              {uncertain.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.assessment?.subquestion_id ?? question.question_id} ·{" "}
                  {c.description ?? c.id}
                </option>
              ))}
            </select>
          </label>
          <label>
            What needs correcting?
            <select
              value={kind}
              disabled={locked}
              onChange={(e) => {
                setKind(e.target.value);
                setUnreadable(false);
                setText("");
              }}
            >
              <option value="recognition">What the student wrote</option>
              <option value="structure">
                Which original page contains this answer
              </option>
            </select>
          </label>
          {kind === "recognition" ? (
            <>
              {selected?.assessment?.alternative_readings.map((value, i) => (
                <button
                  type="button"
                  className="secondary"
                  key={i}
                  disabled={locked}
                  onClick={() => {
                    setText(value);
                    setUnreadable(false);
                  }}
                >
                  {value}
                </button>
              ))}
              <label>
                What did the student write?
                <textarea
                  value={text}
                  disabled={locked || unreadable}
                  onChange={(e) => setText(e.target.value)}
                  placeholder="Copy the visible answer exactly, including any mistakes."
                />
              </label>
              <label className="inline">
                <input
                  type="checkbox"
                  checked={unreadable}
                  disabled={locked}
                  onChange={(e) => {
                    setUnreadable(e.target.checked);
                    setText("");
                  }}
                />
                I cannot read this answer
              </label>
            </>
          ) : (
            <>
              <label>
                This work belongs to
                <select
                  value={targetPart}
                  disabled={locked}
                  onChange={(e) => setTargetPart(e.target.value)}
                >
                  <option value="">The selected part above</option>
                  {grades.questions.flatMap((q) =>
                    q.criteria.map((c) => (
                      <option
                        key={`${q.question_id}|${c.id}`}
                        value={`${q.question_id}|${c.id}`}
                      >
                        {c.assessment?.subquestion_id ?? q.question_id} ·{" "}
                        {c.description ?? c.id}
                      </option>
                    )),
                  )}
                </select>
              </label>
              <label>
                Original answer page
                <select
                  value={page}
                  disabled={locked}
                  onChange={(e) => setPage(e.target.value)}
                >
                  {Array.from(
                    { length: question.source?.page_count ?? 1 },
                    (_, i) => (
                      <option key={i} value={String(i + 1)}>
                        Page {i + 1}
                      </option>
                    ),
                  )}
                </select>
              </label>
            </>
          )}
          <p className="fine-print">
            This changes the source interpretation, not the approved marking
            rules. Only this part and its dependent criteria are regraded.
          </p>
          <button
            disabled={
              locked ||
              !criterion ||
              (kind === "recognition" && !unreadable && !text.trim()) ||
              !authorized
            }
            onClick={() =>
              void perform(async () => {
                const response = await api.json<{
                  run: Run | null;
                  status: string;
                }>(`/submissions/${grades.id}/source-corrections`, "POST", {
                  expected_revision: grades.revision,
                  idempotency_key: token,
                  question_id:
                    kind === "structure" && targetPart
                      ? targetPart.split("|")[0]
                      : question.question_id,
                  criterion_ids: [
                    kind === "structure" && targetPart
                      ? targetPart.split("|")[1]
                      : criterion,
                  ],
                  source_question_id: question.question_id,
                  source_criterion_ids: kind === "structure" ? [criterion] : [],
                  review_elapsed_ms: Math.min(
                    86400000,
                    Date.now() - started.current,
                  ),
                  kind,
                  text,
                  observed_status: unreadable ? "illegible" : "answered",
                  regions:
                    kind === "structure"
                      ? [{ page: Number(page), bbox: [0, 0, 1, 1] }]
                      : [],
                  reason:
                    "Instructor checked the original answer and corrected its interpretation",
                  spend_cap_usd: "0.10",
                  allow_live: true,
                  content_authorized: true,
                });
                setToken(key());
                setMessage(
                  response.run
                    ? "Correction saved. Regrading the affected criteria."
                    : "Correction saved. Regrading needs remaining spending allowance.",
                );
                if (response.run) setRunId(response.run.id);
              })
            }
          >
            Save correction and regrade
          </button>
        </details>
      )}
      {!["APPROVED", "EXPORTED"].includes(grades.status) && (
        <div className="visual-regrade-actions">
          <label className="inline">
            <input
              type="checkbox"
              checked={authorized}
              disabled={locked}
              onChange={(e) => setAuthorized(e.target.checked)}
            />
            Use AI for this review, up to US$0.10 within the existing paper and
            workspace limits.
          </label>
          <button
            className="secondary"
            disabled={locked || !authorized || !grades.assignment_id}
            onClick={startImages}
          >
            Grade this question from images
          </button>
        </div>
      )}
      {(runId || message) && (
        <p role="status" className="alert">
          {message ||
            "Regrading the affected answers… You can leave and return."}
        </p>
      )}
    </section>
  );
}
