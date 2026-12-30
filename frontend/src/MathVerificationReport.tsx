import type { MathVerification, Score } from "./api";
import { readable } from "./api";

export default function MathVerificationReport({
  reports,
  original,
}: {
  reports: MathVerification[];
  original?: Score[] | null;
}) {
  if (!reports.length) return null;
  return (
    <section
      className="math-verification"
      aria-label="Maths verification report"
    >
      <h4>Local maths verification</h4>
      <p>
        These are proposals requiring human review. A pass verifies only the
        configured criterion.
      </p>
      <table>
        <thead>
          <tr>
            <th>Criterion / check</th>
            <th>Outcome</th>
            <th>Observed</th>
            <th>Expected</th>
          </tr>
        </thead>
        <tbody>
          {reports.map((report) => (
            <tr key={report.criterion_id}>
              <td>
                {report.criterion_id} · {readable(report.mode)}
              </td>
              <td>
                {readable(report.outcome)}
                {report.route === "follow_through" ? " · follow-through" : ""}
              </td>
              <td>{report.observed ?? "—"}</td>
              <td>{report.expected ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {reports.map((report) => (
        <details key={report.criterion_id}>
          <summary>
            {report.criterion_id}: {report.reason}
          </summary>
          {report.expression && (
            <p>
              Approved expression: <code>{report.expression}</code>
            </p>
          )}
          {report.inputs.map((input, index) => (
            <div key={index}>
              <p>
                {input.name} = {input.value}
                {input.question_id
                  ? ` · carried from ${input.question_id}`
                  : " · approved reference"}
              </p>
              {input.evidence.map((e, i) => (
                <blockquote key={i}>
                  Page {e.page}: {e.excerpt}
                </blockquote>
              ))}
            </div>
          ))}
          {report.evidence.map((e, index) => (
            <blockquote key={index}>
              Page {e.page}: {e.excerpt}
            </blockquote>
          ))}
        </details>
      ))}
      {original && (
        <details>
          <summary>Original provider proposal before maths checks</summary>
          {original.map((score) => (
            <p key={score.id}>
              {score.id}: {score.points ?? "unresolved"} · {score.reason}
            </p>
          ))}
        </details>
      )}
    </section>
  );
}
