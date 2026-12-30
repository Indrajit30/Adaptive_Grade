import type { Detail, Grades } from "./api";
import PDFSource from "./PDFSource";
import { statusLabel } from "./workflow";

interface Props {
  detail: Detail;
  grades: Grades | null;
  busy: boolean;
  openSubmission: (id: string) => void;
}
export default function RecoveryInspection({
  detail,
  grades,
  busy,
  openSubmission,
}: Props) {
  return (
    <section className="recovery-inspection">
      <div className="alert warning" role="status">
        <strong>Read-only recovery copy.</strong> Your original workspace is
        still active. Editing, grading, exports and background work are disabled
        in this viewer.
      </div>
      <h2>{detail.title}</h2>
      <p className="muted">
        {detail.submissions.length} saved submissions · {detail.rubrics.length}{" "}
        rubric versions
      </p>
      <section className="card backup-card">
        <h3>Rubric versions</h3>
        {detail.rubrics.map((version) => (
          <details key={version.id}>
            <summary>
              Version {version.version_no} · {version.state.toLowerCase()}
            </summary>
            {version.rubric.questions.map((question) => (
              <div className="attempt-criterion" key={question.id}>
                <strong>
                  {question.id} · {question.max_points} points
                </strong>
                <p>{question.prompt}</p>
                {question.reference_answer && (
                  <p>Reference: {question.reference_answer}</p>
                )}
                <ul>
                  {question.criteria.map((c) => (
                    <li key={c.id}>
                      {c.description}: {c.max_points}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </details>
        ))}
      </section>
      <section className="card backup-card">
        <h3>Saved papers and grades</h3>
        <div className="recovery-paper-list">
          {detail.submissions.map((paper) => (
            <button
              className="secondary"
              key={paper.id}
              disabled={busy}
              onClick={() => openSubmission(paper.id)}
            >
              {paper.pseudonym} · {statusLabel(paper.status)}
            </button>
          ))}
        </div>
        {!detail.submissions.length && (
          <p>No confirmed submissions in this assignment.</p>
        )}
      </section>
      {grades && (
        <section>
          <h3>
            {grades.pseudonym} · {grades.total ?? "Unresolved"} /{" "}
            {grades.max_points}
          </h3>
          <p>{statusLabel(grades.status)}</p>
          {grades.questions.map((question) => (
            <article className="card backup-card" key={question.question_id}>
              <h3>
                {question.question_id} · {question.points ?? "Unresolved"} /{" "}
                {question.max_points}
              </h3>
              {(question.source?.kind === "pdf" ||
                question.source?.kind === "image" ||
                question.source?.kind === "docx") &&
                question.source.document_id && (
                  <PDFSource
                    documentId={question.source.document_id}
                    sourceKind={question.source.kind}
                    preparation={question.source.preparation}
                    originalReferences={question.source.original_references}
                    references={question.source.references}
                    pageCount={question.source.page_count}
                  />
                )}
              <blockquote>
                {question.answer_text || "No answer text"}
              </blockquote>
              {question.criteria.map((c) => (
                <p key={c.id}>
                  <strong>
                    {c.id}: {c.points ?? "Unresolved"}
                  </strong>
                  <br />
                  {c.reason}
                </p>
              ))}
            </article>
          ))}
        </section>
      )}
    </section>
  );
}
