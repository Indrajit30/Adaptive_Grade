import { useEffect, useRef, useState } from "react";
import type { Grades, QuestionGrade, Score } from "./api";
import QuestionRecheck from "./QuestionRecheck";
import PDFSource from "./PDFSource";
import { partLabel } from "./recheckConcerns";

const marks = (value: string | number) =>
  Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 });

export default function QuestionBreakdown({
  question,
  grades,
  readOnly,
  onChange,
  onClose,
}: {
  question: QuestionGrade;
  grades?: Grades;
  readOnly?: boolean;
  onChange?: (grades: Grades) => void;
  onClose: () => void;
}) {
  const [reviewing, setReviewing] = useState(false);
  const reviewTrigger = useRef<HTMLButtonElement | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);
  const maximum = (score: Score) =>
    score.maximum_marks ??
    question.approved_context?.criteria.find((rule) => rule.id === score.id)
      ?.max_points;
  const deducted = (score: Score) => {
    const max = maximum(score);
    if (score.points === null || max === undefined) return null;
    return (
      Math.max(
        0,
        Math.round(Number(max) * 100) - Math.round(Number(score.points) * 100),
      ) / 100
    );
  };
  const firstDeduction = question.criteria.find((c) => (deducted(c) ?? 0) > 0);
  const firstPage =
    firstDeduction?.evidence?.[0]?.page ??
    question.source?.references?.[0]?.page ??
    1;
  return (
    <section
      className="card question-breakdown"
      id="question-breakdown"
      aria-labelledby="breakdown-title"
    >
      <div className="recheck-heading">
        <div>
          <h2 id="breakdown-title" ref={heading} tabIndex={-1}>
            {question.question_id} marking breakdown
          </h2>
          <p className="fine-print">Saved marks and explanations</p>
        </div>
        <button type="button" className="secondary" onClick={onClose}>
          Close
        </button>
      </div>
      <p className="breakdown-total">
        <strong>
          {question.points === null
            ? `${marks(question.resolved_points ?? "0")} marks awarded so far`
            : `${marks(question.points)} / ${marks(question.max_points)} marks`}
        </strong>
        {question.points === null && " · Some parts have not been graded yet."}
      </p>
      {question.coding && (
        <section className="coding-evidence">
          <p className="fine-print">
            Python grading ·{" "}
            {question.coding.execution === "tests_run"
              ? "Instructor tests were run in isolation."
              : question.coding.execution === "syntax_error"
                ? "A syntax error prevented execution."
                : "No successful test execution was recorded; source review does not prove the program runs."}
          </p>
          {question.approved_context?.prompt && (
            <p>{question.approved_context.prompt}</p>
          )}
          <h3>Student’s code</h3>
          <pre className="source-code">
            {question.answer_text || "No source was supplied."}
          </pre>
          {question.coding.syntax && (
            <p className="alert error">
              Python syntax error
              {question.coding.syntax.line
                ? ` at line ${question.coding.syntax.line}`
                : ""}
              .
            </p>
          )}
          {question.coding.tests.length > 0 && (
            <ul className="coding-test-results">
              {question.coding.tests.map((test) => (
                <li key={test.criterion_id}>
                  <b>
                    {question.criteria.find((c) => c.id === test.criterion_id)
                      ?.description ?? test.criterion_id}
                    :
                  </b>{" "}
                  {test.status === "not_run"
                    ? "Tests not run — runner unavailable or processing failed; marks remain unresolved."
                    : `${test.passed} / ${test.total} tests passed`}
                  {test.status !== "not_run" &&
                    test.outcomes.some((c) => c.status === "timeout") &&
                    " · Time limit exceeded"}
                  {test.status !== "not_run" &&
                    test.outcomes.some((c) => c.status === "output_limit") &&
                    " · Output limit exceeded"}
                  {test.status !== "not_run" &&
                    test.outcomes.some((c) => c.status === "runtime_error") &&
                    " · Runtime error"}
                  {test.outcomes.some((c) => c.status === "resource_limit") &&
                    " · Resource limit exceeded"}
                  {test.outcomes.length > 1 && (
                    <details>
                      <summary>Test details</summary>
                      <ol>
                        {test.outcomes.map((outcome, index) => (
                          <li key={index}>
                            Test {index + 1}:{" "}
                            {(
                              {
                                passed: "Passed",
                                failed: "Wrong output",
                                syntax_error: "Syntax error; not executed",
                                runtime_error: "Runtime error",
                                timeout: "Time limit exceeded",
                                resource_limit: "Resource limit exceeded",
                                output_limit: "Output limit exceeded",
                                unavailable: "Runner unavailable",
                                infrastructure_error: "Processing failed",
                                not_run: "Not run",
                              } as Record<string, string>
                            )[outcome.status] ?? "Needs review"}
                          </li>
                        ))}
                      </ol>
                    </details>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {question.criteria.length === 0 && (
        <p>No detailed marking explanation was saved for this question.</p>
      )}
      {question.review &&
        !question.criteria.some(
          (c) => c.points === null || c.assessment?.requires_review,
        ) &&
        grades && (
          <button
            type="button"
            className="secondary simple-recheck"
            onClick={() => setReviewing(true)}
          >
            Recheck {question.question_id}
          </button>
        )}
      {question.criteria.map((score) => {
        const review =
          score.points === null || !!score.assessment?.requires_review;
        const max = maximum(score);
        const rule = question.approved_context?.criteria.find(
          (r) => r.id === score.id,
        );
        const description = score.description ?? rule?.description;
        const reviewer =
          score.assessment?.manual_override ||
          (!score.assessment && question.state === "HUMAN_RESOLVED");
        const explanation = score.reason?.trim();
        return (
          <article
            key={score.id}
            className={`breakdown-part ${review ? "breakdown-part--review" : ""}`}
          >
            <div className="breakdown-part-heading">
              <h3>{partLabel(question, score)}</h3>
              <strong
                className={`score-badge score-badge--${score.points === null ? "pending" : Number(score.points) === 0 ? "zero" : max !== undefined && Number(score.points) === Number(max) ? "full" : "partial"}`}
              >
                {score.points === null
                  ? "Not graded"
                  : `${marks(score.points)}${max !== undefined ? ` / ${marks(max)}` : ""}`}
              </strong>
            </div>
            {description &&
              !partLabel(question, score).includes(description) && (
                <p>{description}</p>
              )}
            {!score.assessment?.observed_answer &&
              !score.assessment?.observed_working?.length && (
                <div className="breakdown-answer">
                  <h4>Student’s answer</h4>
                  <p className="recheck-answer">
                    {(question.coding
                      ? "Source code is shown above."
                      : question.answer_text) ||
                      "No separate reading was saved for this part. See the original answer below."}
                  </p>
                </div>
              )}
            {(score.assessment?.observed_answer ||
              score.assessment?.observed_working?.length) && (
              <div className="breakdown-answer">
                <h4>Student’s answer</h4>
                {score.assessment.observed_answer && (
                  <p className="recheck-answer">
                    {score.assessment.observed_answer}
                  </p>
                )}
                {!!score.assessment.observed_working?.length && (
                  <ul>
                    {score.assessment.observed_working.map((line, i) => (
                      <li key={i}>{line}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}
            <p>
              <b>
                {reviewer ? "Reviewer’s explanation:" : "Grading explanation:"}
              </b>{" "}
              {explanation && !/^[A-Z_]+$/.test(explanation)
                ? explanation
                : score.points === null
                  ? "This part has not been fully assessed."
                  : "No specific explanation was saved for this part."}
            </p>
            {review && grades && (
              <button
                type="button"
                className="secondary simple-recheck"
                onClick={(event) => {
                  reviewTrigger.current = event.currentTarget;
                  setReviewing(true);
                }}
              >
                Recheck {partLabel(question, score).split(" · ")[0]}
              </button>
            )}
          </article>
        );
      })}
      {question.approved_context && (
        <details className="recheck-scheme">
          <summary>Marking scheme</summary>
          <p>{question.approved_context.prompt}</p>
          <p className="recheck-answer">
            {question.approved_context.reference_answer ||
              question.approved_context.expected?.choice ||
              question.approved_context.expected?.value ||
              "The criteria and maximum marks are shown above."}
          </p>
        </details>
      )}
      {!question.coding && question.source?.document_id && (
        <details
          className="recheck-scheme"
          open={!question.criteria.some((c) => c.assessment?.observed_answer)}
        >
          <summary>Original answer</summary>
          {question.source?.document_id ? (
            <PDFSource
              documentId={question.source.document_id}
              sourceKind={question.source.kind}
              references={question.source.references}
              pageCount={question.source.page_count}
              initialPage={firstPage}
              preparation={question.source.preparation}
              originalReferences={question.source.original_references}
            />
          ) : (
            <p className="recheck-answer">{question.answer_text}</p>
          )}
        </details>
      )}
      {reviewing && grades && (
        <QuestionRecheck
          grades={grades}
          question={question}
          readOnly={readOnly}
          onChange={onChange}
          onClose={() => {
            setReviewing(false);
            reviewTrigger.current?.focus();
          }}
        />
      )}
    </section>
  );
}
