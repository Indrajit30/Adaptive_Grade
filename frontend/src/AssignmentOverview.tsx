import type { Detail } from "./api";
import {
  canGrade,
  canResumeGrading,
  needsReview,
  isApproved,
  statusLabel,
} from "./workflow";

type Destination = "rubric" | "submissions" | "review";
interface Props {
  detail: Detail;
  busy: boolean;
  navigate: (tab: Destination) => void;
  openSubmission: (id: string) => void;
}

export default function AssignmentOverview({
  detail,
  busy,
  navigate,
  openSubmission,
}: Props) {
  const approvedRubric = detail.rubrics.find((r) => r.state === "APPROVED");
  const ready = detail.submissions.filter(
    (s) => canGrade(s) || canResumeGrading(s),
  );
  const review = detail.submissions.filter(needsReview);
  const approved = detail.submissions.filter(isApproved);
  const inProgress = detail.submissions.filter((s) => s.status === "GRADING");
  const next = !approvedRubric
    ? {
        title: "Set up your marking rubric",
        description:
          "Import a marking scheme or enter your questions and marks. Review and approve the rubric before adding papers.",
        action: "Set up rubric",
        destination: "rubric" as Destination,
      }
    : review.length
      ? {
          title: `${review.length} ${review.length === 1 ? "paper needs" : "papers need"} your review`,
          description:
            "Compare the original answers with the proposed marks, resolve questions and approve each final grade.",
          action: "Continue reviewing",
          destination: "review" as Destination,
        }
      : ready.length
        ? {
            title: `${ready.length} ${ready.length === 1 ? "paper is" : "papers are"} ready to grade`,
            description:
              "Select confirmed submissions and start grading. You can add more papers at any time.",
            action: "Grade papers",
            destination: "submissions" as Destination,
          }
        : inProgress.length
          ? {
              title: "Grading is in progress",
              description:
                "Open your submissions to check their current status.",
              action: "View submissions",
              destination: "submissions" as Destination,
            }
          : approved.length
            ? {
                title: "Approved grades are ready",
                description:
                  "Open a result to export its approved grading run, or add more papers to this assignment.",
                action: "View approved results",
                destination: "review" as Destination,
              }
            : {
                title: "Your rubric is ready. Add your papers.",
                description:
                  "Paste Canvas answers, upload a PDF/image, or add a PDF batch. Finish each document's page and answer mapping checks before grading.",
                action: "Add or resume papers",
                destination: "submissions" as Destination,
              };
  const goNext = () => {
    if (next.destination === "review") {
      const first = review[0] ?? approved[0];
      if (first) {
        openSubmission(first.id);
        return;
      }
    }
    navigate(next.destination);
  };
  const recent = [...review, ...ready, ...inProgress, ...approved].slice(0, 5);
  return (
    <section className="assignment-overview" aria-label="Assignment overview">
      <div className="next-action card">
        <div>
          <p className="eyebrow">NEXT STEP</p>
          <h2>{next.title}</h2>
          <p>{next.description}</p>
        </div>
        <button
          disabled={
            busy ||
            (detail.status === "ARCHIVED" && next.destination !== "review")
          }
          onClick={goNext}
        >
          {next.action}
          <span aria-hidden="true"> →</span>
        </button>
      </div>
      <div
        className="overview-metrics"
        aria-label="Confirmed submission counts"
      >
        <div className="metric">
          <strong>{detail.submissions.length}</strong>
          <span>Confirmed submissions</span>
        </div>
        <button
          className="metric"
          disabled={busy}
          onClick={() => navigate("submissions")}
        >
          <strong>{ready.length}</strong>
          <span>Ready to grade / retry</span>
        </button>
        <button
          className="metric"
          disabled={busy}
          onClick={() =>
            review[0] ? openSubmission(review[0].id) : navigate("review")
          }
        >
          <strong>{review.length}</strong>
          <span>Need review or approval</span>
        </button>
        <button
          className="metric"
          disabled={busy}
          onClick={() =>
            approved[0] ? openSubmission(approved[0].id) : navigate("review")
          }
        >
          <strong>{approved.length}</strong>
          <span>Approved / exported</span>
        </button>
      </div>
      <div className="overview-columns">
        <section className="card workflow-guide">
          <div className="card-heading">
            <h3>Your grading workflow</h3>
            <span className="muted">Three steps</span>
          </div>
          <ol>
            {[
              {
                title: "Prepare the rubric",
                text: approvedRubric
                  ? `Version ${approvedRubric.version_no} approved. Create a new draft for changes.`
                  : "Set questions, expected answers and marks, then approve.",
                tab: "rubric" as Destination,
                done: !!approvedRubric,
              },
              {
                title: "Add and grade papers",
                text: "Paste answers or upload PDFs/images. Check document mappings, then select papers to grade.",
                tab: "submissions" as Destination,
                done:
                  detail.submissions.length > 0 &&
                  detail.submissions.every(
                    (s) =>
                      !canGrade(s) &&
                      !canResumeGrading(s) &&
                      s.status !== "GRADING",
                  ),
              },
              {
                title: "Review, approve and export",
                text: "Check proposed marks against the original work and approve final grades.",
                tab: "review" as Destination,
                done:
                  detail.submissions.length > 0 &&
                  approved.length === detail.submissions.length,
              },
            ].map((step, index) => (
              <li key={step.tab}>
                <span
                  className={`step-number ${step.done ? "complete" : ""}`}
                  aria-label={step.done ? "Completed" : `Step ${index + 1}`}
                >
                  {step.done ? "✓" : index + 1}
                </span>
                <div>
                  <button
                    className="text-button"
                    disabled={busy}
                    onClick={() => navigate(step.tab)}
                  >
                    {step.title}
                  </button>
                  <p>{step.text}</p>
                </div>
              </li>
            ))}
          </ol>
        </section>
        <section className="card overview-papers">
          <div className="card-heading">
            <h3>Papers to pick up</h3>
            <button
              className="text-button"
              disabled={busy}
              onClick={() => navigate("submissions")}
            >
              View all
            </button>
          </div>
          {recent.length ? (
            <ul>
              {recent.map((s) => (
                <li key={s.id}>
                  <div>
                    <strong>{s.pseudonym}</strong>
                    <small>{statusLabel(s.status)}</small>
                  </div>
                  <button
                    className="secondary"
                    disabled={busy}
                    aria-label={`Open ${s.pseudonym}`}
                    onClick={() =>
                      canGrade(s) ||
                      canResumeGrading(s) ||
                      s.status === "GRADING"
                        ? navigate("submissions")
                        : openSubmission(s.id)
                    }
                  >
                    {canGrade(s)
                      ? "Grade"
                      : canResumeGrading(s)
                        ? "Resume"
                        : "Open"}
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <div className="overview-empty">
              <p>No confirmed papers yet.</p>
              <p className="muted">
                Uploaded documents appear here after you confirm their mappings.
                Saved uploads are in Submissions.
              </p>
            </div>
          )}
        </section>
      </div>
      <p className="workspace-note">
        {detail.live_grading_enabled
          ? "AI grading is available when explicitly selected."
          : "Offline mode: text grades are demo proposals; local numeric checks remain available."}{" "}
        Every final grade needs your approval.
      </p>
    </section>
  );
}
