import { useRef, useState } from "react";
import type { Grades } from "./api";
import QuestionBreakdown from "./QuestionBreakdown";
import { flaggedParts, partLabel } from "./recheckConcerns";

const marks = (value: string) =>
  Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 });

export default function SimpleResults({
  grades,
  readOnly = false,
  onChange,
  onApprove,
  busy = false,
}: {
  grades: Grades;
  readOnly?: boolean;
  onChange?: (grades: Grades) => void;
  onApprove?: () => void;
  busy?: boolean;
}) {
  const [selection, setSelection] = useState<{
    paper: string;
    question: string;
    view: "recheck" | "breakdown";
  } | null>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const selected =
    selection && selection.paper === grades.id
      ? grades.questions.find((q) => q.question_id === selection.question)
      : undefined;
  const working = ["GRADING", "PROCESSING", "UPLOADED"].includes(grades.status);
  const hasMarks = grades.questions.some((q) =>
    q.criteria.some((c) => c.points !== null),
  );
  const operationalCodes = new Set([
    "BUDGET_LIMIT",
    "PROVIDER_INPUT_LIMIT",
    "VISUAL_RENDER_FAILED",
    "VISUAL_CONTEXT_LIMIT",
    "PROVIDER_ERROR",
    "PROVIDER_TIMEOUT",
    "PROVIDER_CONNECTION",
    "INVALID_PROVIDER_OUTPUT",
    "INPUT_TOKEN_COUNT_FAILED",
  ]);
  const failed =
    grades.status === "FAILED" ||
    (!working &&
      !hasMarks &&
      grades.questions.some((q) =>
        q.criteria.some((c) => operationalCodes.has(c.reason)),
      ));
  const flagged =
    working || failed
      ? []
      : grades.questions.filter(
          (q) =>
            q.points === null ||
            !!q.review ||
            q.criteria.some((c) => c.assessment?.requires_review),
        );
  return (
    <section className="simple-results" aria-label="Exam results">
      <div className="card simple-result-summary">
        <p className="eyebrow">
          {working
            ? "GRADING"
            : failed
              ? "PROCESSING STOPPED"
              : ["APPROVED", "EXPORTED"].includes(grades.status)
                ? "APPROVED MARKS"
                : "MARKS"}
        </p>
        <h2>{grades.pseudonym}</h2>
        {grades.grading_style && (
          <p className="fine-print">
            Grading style:{" "}
            {grades.grading_style === "lenient" ? "Lenient" : "Normal"}
          </p>
        )}
        <strong className="simple-total">
          {working
            ? "Grading in progress…"
            : failed && !hasMarks
              ? "Grading failed"
              : grades.total !== null
                ? `${marks(grades.total)} / ${marks(grades.max_points)}`
                : `${marks(grades.provisional_points ?? "0")} marks assessed`}
        </strong>
        {!working && grades.total === null && (
          <p>
            {failed && !hasMarks ? (
              "The paper has not been graded. This is not a score of zero."
            ) : (
              <>
                {marks(grades.unresolved_maximum ?? grades.max_points)} marks
                have not been graded. The total is incomplete.
              </>
            )}
          </p>
        )}
        {!readOnly && onApprove && !working && !failed && (
          <div className="approval-actions">
            {["APPROVED", "EXPORTED"].includes(grades.status) ? (
              <strong className="simple-clear">Approved</strong>
            ) : (
              <>
                <button
                  type="button"
                  disabled={
                    busy ||
                    grades.status !== "READY_FOR_APPROVAL" ||
                    grades.total === null ||
                    flagged.length > 0
                  }
                  onClick={onApprove}
                >
                  Approve marks
                </button>
                {(flagged.length > 0 || grades.total === null) && (
                  <span className="fine-print">
                    Resolve the flagged questions before approving.
                  </span>
                )}
              </>
            )}
          </div>
        )}
      </div>
      {failed && (
        <div className="alert warning" role="status">
          <strong>A processing problem stopped grading.</strong>
          <p>
            {hasMarks
              ? "Saved marks are shown below; unfinished questions remain ungraded."
              : "No usable marks were saved."}
          </p>
        </div>
      )}
      {flagged.length > 0 && (
        <div className="alert warning" role="status">
          <strong>
            {Array.from(
              new Set(
                flagged.flatMap((q) => {
                  const parts = flaggedParts(q);
                  return parts.length
                    ? parts.map((c) => partLabel(q, c).split(" · ")[0])
                    : [q.question_id];
                }),
              ),
            ).join(", ")}{" "}
            require rechecking.
          </strong>
        </div>
      )}
      {!working && !failed && flagged.length === 0 && (
        <p className="simple-clear">
          Grading finished. No issues were flagged.
        </p>
      )}
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Question</th>
              <th>Marks</th>
              <th>Note</th>
            </tr>
          </thead>
          <tbody>
            {grades.questions.map((q) => (
              <tr key={q.question_id}>
                <th scope="row">{q.question_id}</th>
                <td>
                  {q.points === null
                    ? working
                      ? "In progress"
                      : q.resolved_points !== undefined &&
                          q.unresolved_maximum !== undefined &&
                          Number(q.unresolved_maximum) < Number(q.max_points)
                        ? `${marks(q.resolved_points)} assessed · ${marks(q.unresolved_maximum)} pending`
                        : "Not graded"
                    : `${marks(q.points)} / ${marks(q.max_points)}`}
                </td>
                <td>
                  <div className="question-result-actions">
                    {working ? (
                      ""
                    ) : failed && q.points === null ? (
                      "Not completed"
                    ) : flagged.includes(q) ? (
                      <span className="review-label">Review needed</span>
                    ) : (
                      "Graded"
                    )}
                    {!working &&
                      (q.criteria.length > 0 || q.points !== null) && (
                        <button
                          type="button"
                          className="secondary simple-breakdown"
                          aria-label={`View breakdown ${q.question_id}`}
                          aria-expanded={
                            selected?.question_id === q.question_id &&
                            selection?.view === "breakdown"
                          }
                          aria-controls={
                            selected && selection?.view === "breakdown"
                              ? "question-breakdown"
                              : undefined
                          }
                          onClick={(event) => {
                            trigger.current = event.currentTarget;
                            setSelection({
                              paper: grades.id,
                              question: q.question_id,
                              view: "breakdown",
                            });
                          }}
                        >
                          View breakdown
                        </button>
                      )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {selected && selection?.view === "breakdown" && (
        <QuestionBreakdown
          key={`${grades.id}:${selected.question_id}:breakdown`}
          question={selected}
          grades={grades}
          readOnly={readOnly}
          onChange={onChange}
          onClose={() => {
            setSelection(null);
            trigger.current?.focus();
          }}
        />
      )}
    </section>
  );
}
