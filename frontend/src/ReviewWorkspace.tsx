import { useEffect, useState } from "react";
import { api, readable } from "./api";
import type { Grades } from "./api";
import MathVerificationReport from "./MathVerificationReport";
import PDFSource from "./PDFSource";
import VisualReview from "./VisualReview";
import { statusLabel, statusTone } from "./workflow";

interface Props {
  onPrepareAnswers?: () => void;
  grades: Grades;
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  onChange: (value: Grades) => Promise<void>;
}

export default function ReviewWorkspace({
  onPrepareAnswers,
  grades,
  busy,
  perform,
  onChange,
}: Props) {
  const [questionId, setQuestionId] = useState("");
  const question =
    grades.questions.find((q) => q.question_id === questionId) ??
    grades.questions.find((q) => q.review) ??
    grades.questions[0];
  const [points, setPoints] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  useEffect(() => {
    setQuestionId("");
  }, [grades.id]);
  useEffect(() => {
    setPoints(
      Object.fromEntries(
        question?.criteria.map((c) => [c.id, c.points ?? ""]) ?? [],
      ),
    );
    setReason("");
  }, [grades.id, question?.question_id, question?.review?.id]);
  if (!question)
    return (
      <div className="empty small">
        This submission has no grading results yet.
      </div>
    );
  const openReviews = grades.questions.filter((q) => q.review).length;
  const answersNotReady = !!grades.grading_readiness;
  const unresolved = grades.questions.filter((q) => q.points === null).length;
  const visual =
    !!grades.visual_grading_enabled &&
    !!question.source?.document_id &&
    question.source.kind !== "docx";
  const sourceIssue =
    visual &&
    ((!question.criteria.some((c) => c.assessment) &&
      question.answer_status === "ambiguous") ||
      question.criteria.some(
        (c) =>
          c.assessment &&
          (c.assessment.recognition !== "resolved" ||
            c.assessment.structure !== "resolved"),
      ));
  const next = grades.questions.find(
    (q) => q.review && q.question_id !== question.question_id,
  );

  return (
    <section className="review-workspace">
      <div className="section-heading">
        <div>
          <h2>{grades.pseudonym}</h2>
          <p className="muted">
            Compare the original work with the proposed marks before approving.
          </p>
        </div>
      </div>
      <div className="result-banner">
        <div>
          <p className="eyebrow">
            {grades.status === "APPROVED" || grades.status === "EXPORTED"
              ? "APPROVED RESULT"
              : "PROPOSED RESULT"}
          </p>
          <strong>
            {answersNotReady
              ? "Answers need preparation"
              : grades.total === null
                ? "Pending review"
                : `${grades.total} / ${grades.max_points}`}
          </strong>
          {grades.total === null && grades.provisional_points !== undefined && (
            <p>
              <b>{grades.provisional_points} proposed marks assessed</b> · up to{" "}
              {grades.unresolved_maximum} marks unresolved. This is not a final
              grade.
            </p>
          )}
        </div>
        <span className={`badge status-${statusTone(grades.status)}`}>
          {statusLabel(grades.status)}
        </span>
        <button
          disabled={busy || grades.status !== "READY_FOR_APPROVAL"}
          onClick={() =>
            void perform(async () => {
              const result = await api.json<Grades>(
                `/submissions/${grades.id}/approve`,
                "POST",
                { expected_revision: grades.revision },
              );
              await onChange(result);
            })
          }
        >
          Approve final grade
        </button>
      </div>
      {answersNotReady && !visual && (
        <div className="grading-input-blocked" role="status">
          <span className="review-badge review-badge--help">
            AI could not grade these answers
          </span>
          <h3>Prepare the answer text first</h3>
          <p>
            {grades.questions.every((q) => !q.answer_text.trim())
              ? "The PDF was attached, but the saved answer drafts were not included in this submission. There is no answer text for the AI to grade."
              : "The answers are still marked unclear. Check the readings and save readable answers before asking AI to grade them."}
          </p>
          <button
            disabled={
              busy ||
              !onPrepareAnswers ||
              !grades.grading_readiness?.can_prepare
            }
            onClick={onPrepareAnswers}
          >
            {grades.grading_readiness?.prepared_document_id
              ? "Open answers for AI grading"
              : "Prepare answers for AI grading"}
          </button>
          <p className="fine-print">
            Loads saved readings where available into an editable copy, with no
            new AI reading charge. Existing marks and history are preserved. You
            do not have to enter marks manually to prepare the answers.
          </p>
        </div>
      )}
      {grades.status !== "APPROVED" && grades.status !== "EXPORTED" && (
        <p className="review-guidance" role="status">
          {answersNotReady
            ? "These are unresolved placeholders, not AI-awarded marks. Prepare the answers using the button above."
            : openReviews
              ? `${openReviews} ${openReviews === 1 ? "question needs" : "questions need"} review. Open each flagged question, enter any missing marks and record your reason.`
              : unresolved
                ? `${unresolved} ${unresolved === 1 ? "question has" : "questions have"} unresolved marks. Finish grading before approval.`
                : "All question marks are resolved. Check the source answers, then approve the final grade when you are satisfied."}
        </p>
      )}
      <nav className="question-nav" aria-label="Questions">
        {grades.questions.map((q) => (
          <button
            key={q.question_id}
            disabled={busy}
            aria-pressed={q.question_id === question.question_id}
            onClick={() => setQuestionId(q.question_id)}
          >
            {q.question_id}
            <span>
              {answersNotReady && q.points === null
                ? "Needs answer text"
                : (q.points ?? "Pending")}
              {q.review ? " · review" : ""}
            </span>
          </button>
        ))}
      </nav>
      {question.source?.transcriptions?.length ? (
        <p className="alert">
          This answer includes a human-checked transcription. Compare the
          original highlighted region before approving the grade.
        </p>
      ) : null}
      <div className="review-grid">
        <article className="card source">
          <div className="card-heading">
            <h3>
              {question.question_id} ·{" "}
              {question.source?.kind === "pdf"
                ? "Original PDF answer"
                : question.source?.kind === "image"
                  ? "Original image answer"
                  : question.source?.kind === "docx"
                    ? "DOCX text answer"
                    : "Original typed answer"}
            </h3>
            <span className="badge subtle">
              {question.grading_strategy?.includes("visual")
                ? "Image evidence"
                : readable(question.answer_status)}
            </span>
          </div>
          {(question.source?.kind === "pdf" ||
            question.source?.kind === "image" ||
            question.source?.kind === "docx") &&
            question.source.document_id && (
              <PDFSource
                key={question.question_id}
                documentId={question.source.document_id}
                sourceKind={question.source.kind}
                preparation={question.source.preparation}
                originalReferences={question.source.original_references}
                references={question.source.references}
                pageCount={question.source.page_count}
                initialPage={question.source.references?.[0]?.page ?? 1}
              />
            )}
          {question.grading_strategy?.includes("visual") ? (
            <details>
              <summary>Supporting transcription (may be incomplete)</summary>
              <blockquote>
                {question.answer_text ||
                  "No transcription was needed for visual grading."}
              </blockquote>
            </details>
          ) : (
            <blockquote>
              {question.answer_text || "(No answer text)"}
            </blockquote>
          )}
          {question.attempts.map((attempt) => (
            <details key={attempt.id}>
              <summary>
                Grading attempt ·{" "}
                {attempt.provider === "fake"
                  ? "simulated text grader"
                  : attempt.provider}
              </summary>
              <p className="muted">{attempt.model}</p>
              <MathVerificationReport
                reports={attempt.result.math_verification ?? []}
                original={attempt.result.provider_proposal}
              />

              {attempt.result.criteria.map((c) => (
                <div className="attempt-criterion" key={c.id}>
                  <strong>
                    {c.id}: {c.points ?? "unresolved"}
                  </strong>
                  <p>{c.reason}</p>
                  {c.evidence.map((e, i) => (
                    <p className="evidence" key={i}>
                      Source page {e.page} · hash {e.sha256.slice(0, 12)}…<br />
                      {e.excerpt}
                    </p>
                  ))}
                </div>
              ))}
            </details>
          ))}
        </article>
        <article className="card marks">
          <div className="card-heading">
            <h3>Criterion marks</h3>
            <span className="badge">{readable(question.state)}</span>
          </div>
          {visual && (
            <VisualReview
              grades={grades}
              question={question}
              busy={busy}
              perform={perform}
              onChange={onChange}
            />
          )}
          {answersNotReady && !visual && (
            <p>
              AI marks will appear after the answer text is ready and an AI
              grading run is completed.
            </p>
          )}
          <details
            className="manual-mark-options"
            open={!answersNotReady && !sourceIssue}
          >
            <summary hidden={!answersNotReady && !sourceIssue}>
              Enter marks manually (optional)
            </summary>
            {question.review && (
              <div className="alert warning">
                Review needed: {readable(question.review.reason)}
              </div>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (!question.review) return;
                void perform(async () => {
                  const updated = await api.json<Grades>(
                    `/reviews/${question.review!.id}/resolve`,
                    "POST",
                    {
                      expected_revision: question.review!.revision,
                      reason,
                      criteria: question.criteria.map((c) => ({
                        id: c.id,
                        points: points[c.id],
                      })),
                    },
                  );
                  await onChange(updated);
                });
              }}
            >
              {question.criteria.map((c) => (
                <div className="score-row" key={c.id}>
                  <label>
                    {c.id}
                    {question.review ? (
                      <input
                        aria-label={`${c.id} resolved points`}
                        type="number"
                        min="0"
                        step="0.01"
                        required
                        disabled={busy}
                        value={points[c.id] ?? ""}
                        placeholder="Unresolved"
                        onChange={(e) =>
                          setPoints({ ...points, [c.id]: e.target.value })
                        }
                      />
                    ) : (
                      <strong>{c.points ?? "Unresolved"}</strong>
                    )}
                  </label>
                  <p className="muted">{c.reason}</p>
                </div>
              ))}
              {question.review && (
                <>
                  <label>
                    Reason for decision
                    <textarea
                      required
                      maxLength={2000}
                      rows={3}
                      disabled={busy}
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      placeholder="Explain how the source supports these marks."
                    />
                  </label>
                  <button
                    disabled={
                      busy ||
                      !reason.trim() ||
                      question.criteria.some((c) => !points[c.id])
                    }
                  >
                    Resolve review
                  </button>
                </>
              )}
            </form>
            {!question.review && (
              <p className="fine-print">
                {question.state === "HUMAN_RESOLVED"
                  ? "Human correction recorded. The original proposal is preserved."
                  : "Validated proposal. Final instructor approval is still required."}
              </p>
            )}
            {!question.review &&
              ["REVIEW_REQUIRED", "READY_FOR_APPROVAL"].includes(
                grades.status,
              ) && (
                <button
                  className="secondary"
                  disabled={busy || question.state === "PENDING"}
                  onClick={() =>
                    void perform(async () => {
                      const updated = await api.json<Grades>(
                        `/submissions/${grades.id}/questions/${encodeURIComponent(question.question_id)}/reviews`,
                        "POST",
                        {
                          expected_revision: grades.revision,
                          reason:
                            "Instructor requested review of proposed marks",
                        },
                      );
                      await onChange(updated);
                    })
                  }
                >
                  Review or change these marks
                </button>
              )}
            {next && (
              <button
                className="text-button"
                disabled={busy}
                onClick={() => setQuestionId(next.question_id)}
              >
                Next flagged question →
              </button>
            )}
          </details>
        </article>
      </div>
    </section>
  );
}
