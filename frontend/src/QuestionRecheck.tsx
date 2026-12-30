import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Grades, QuestionGrade, Score } from "./api";
import PDFSource from "./PDFSource";
import { flaggedParts, recheckConcern } from "./recheckConcerns";

const marks = (value: string) =>
  Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 });

export default function QuestionRecheck({
  grades,
  question,
  readOnly = false,
  onChange,
  onClose,
}: {
  grades: Grades;
  question: QuestionGrade;
  readOnly?: boolean;
  onChange?: (grades: Grades) => void;
  onClose: () => void;
}) {
  const [points, setPoints] = useState<Record<string, string>>(
    Object.fromEntries(question.criteria.map((c) => [c.id, c.points ?? ""])),
  );
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const submitting = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const locked =
    readOnly ||
    saving ||
    ["GRADING", "APPROVED", "EXPORTED"].includes(grades.status);
  const editable = !!onChange && !!question.review && !readOnly;
  const affected = flaggedParts(question);
  const source = question.source;
  const firstPage =
    affected.flatMap((c) => c.evidence ?? [])[0]?.page ??
    source?.references?.[0]?.page ??
    1;

  useEffect(() => {
    heading.current?.focus();
  }, []);

  const renderPart = (c: Score) => {
    const rule = question.approved_context?.criteria.find((r) => r.id === c.id);
    const flagged = affected.includes(c);
    const originalStep = Math.round(Number(rule?.increment ?? "0.01") * 100);
    const gcd = (a: number, b: number): number => (b ? gcd(b, a % b) : a);
    const step =
      (question.routing_policy ?? grades.routing_policy) === "selective-v2"
        ? (originalStep * 50) / gcd(originalStep, 50) / 100
        : (rule?.increment ?? "0.01");
    const concern = recheckConcern(c);
    return (
      <article
        key={c.id}
        className={`recheck-part${flagged ? " recheck-part--flagged" : ""}`}
      >
        <h4>
          {c.assessment?.subquestion_id ?? c.id} ·{" "}
          {c.description ?? rule?.description ?? "Marks"}
        </h4>
        {flagged && (
          <div className="recheck-concern">
            <strong>Why this part needs checking: {concern.title}</strong>
            <p>{concern.message}</p>
            {concern.details.length > 0 && (
              <ul>
                {concern.details.map((detail) => (
                  <li key={detail}>{detail}</li>
                ))}
              </ul>
            )}
          </div>
        )}
        {c.assessment?.observed_answer && (
          <p>
            <b>AI read:</b> {c.assessment.observed_answer}
          </p>
        )}
        {flagged && c.assessment?.inferred_interpretation && (
          <p>
            <b>AI’s interpretation:</b> {c.assessment.inferred_interpretation}
          </p>
        )}
        {c.reason && !/^[A-Z_]+$/.test(c.reason) && (
          <p>
            <b>Grading note:</b> {c.reason}
          </p>
        )}
        <label>
          Marks
          {c.maximum_marks || rule
            ? ` (out of ${marks(c.maximum_marks ?? rule!.max_points)})`
            : ""}
          {editable ? (
            <input
              type="number"
              min="0"
              max={c.maximum_marks ?? rule?.max_points}
              step={step}
              required
              disabled={locked}
              aria-label={`${question.question_id} ${c.id} marks`}
              placeholder="Not graded"
              value={points[c.id] ?? ""}
              onChange={(event) =>
                setPoints({ ...points, [c.id]: event.target.value })
              }
            />
          ) : (
            <strong>
              {c.points === null ? "Not graded" : marks(c.points)}
            </strong>
          )}
        </label>
      </article>
    );
  };

  return (
    <section
      className="card question-recheck"
      aria-labelledby="recheck-title"
      id="question-recheck"
    >
      <div className="recheck-heading">
        <div>
          <h2 id="recheck-title" ref={heading} tabIndex={-1}>
            Recheck {question.question_id}
          </h2>
          <p className="fine-print">
            Compare the original answer and marks. Reviewing this panel is free.
          </p>
        </div>
        <button
          type="button"
          className="secondary"
          disabled={saving}
          onClick={onClose}
        >
          Close
        </button>
      </div>
      {error && (
        <p className="alert warning" role="alert">
          {error}
        </p>
      )}
      {message && (
        <p className="alert" role="status">
          {message}
        </p>
      )}
      <div className="recheck-layout">
        <div className="recheck-source">
          <h3>Original answer</h3>
          {question.coding ? (
            <pre className="source-code">
              {question.answer_text || "No source was supplied."}
            </pre>
          ) : source?.document_id ? (
            <PDFSource
              documentId={source.document_id}
              sourceKind={source.kind}
              references={source.references}
              pageCount={source.page_count}
              initialPage={firstPage}
              preparation={source.preparation}
              originalReferences={source.original_references}
            />
          ) : question.answer_text ? (
            <p className="recheck-answer">{question.answer_text}</p>
          ) : (
            <p>The original answer preview is unavailable for this question.</p>
          )}
        </div>
        <div>
          <h3>
            {affected.length
              ? "Parts to check"
              : question.review
                ? "Check the proposed marks"
                : "Recheck saved"}
          </h3>
          {affected.length === 0 && question.review && (
            <p>
              Compare the answer with the marking scheme, then confirm or adjust
              the marks.
            </p>
          )}
          <form
            onSubmit={async (event) => {
              event.preventDefault();
              if (!question.review || locked || !onChange || submitting.current)
                return;
              submitting.current = true;
              setSaving(true);
              setError("");
              setMessage("");
              try {
                const updated = await api.json<Grades>(
                  `/reviews/${question.review.id}/resolve`,
                  "POST",
                  {
                    expected_revision: question.review.revision,
                    reason: reason.trim(),
                    criteria: question.criteria.map((c) => ({
                      id: c.id,
                      points: points[c.id],
                    })),
                  },
                );
                onChange(updated);
                setMessage(
                  "Recheck saved. The marks and total have been updated.",
                );
              } catch (e) {
                setError(
                  e instanceof Error
                    ? e.message
                    : "Could not save this recheck.",
                );
              } finally {
                setSaving(false);
                submitting.current = false;
              }
            }}
          >
            {(affected.length ? affected : question.criteria).map(renderPart)}
            {affected.length > 0 &&
              affected.length < question.criteria.length && (
                <details className="recheck-scheme">
                  <summary>Other marks</summary>
                  {question.criteria
                    .filter((c) => !affected.includes(c))
                    .map(renderPart)}
                </details>
              )}
            {question.approved_context && (
              <details className="recheck-scheme">
                <summary>Marking scheme</summary>
                <p>{question.approved_context.prompt}</p>
                <p className="recheck-answer">
                  {question.approved_context.reference_answer ||
                    question.approved_context.expected?.choice ||
                    question.approved_context.expected?.value ||
                    "Use the marks and criteria shown above."}
                </p>
              </details>
            )}
            {editable && (
              <div className="recheck-save">
                <label>
                  What did you check or change?
                  <textarea
                    required
                    rows={2}
                    maxLength={2000}
                    value={reason}
                    disabled={locked}
                    onChange={(event) => setReason(event.target.value)}
                    placeholder="Briefly explain your decision."
                  />
                </label>
                <button
                  disabled={
                    locked ||
                    !reason.trim() ||
                    question.criteria.some((c) => !points[c.id]?.trim())
                  }
                >
                  {saving ? "Saving…" : "Save checked marks"}
                </button>
                <span className="fine-print">
                  Free · updates this question’s proposed marks
                </span>
              </div>
            )}
          </form>
        </div>
      </div>
    </section>
  );
}
