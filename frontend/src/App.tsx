import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Assignment, Course, Detail, Grades } from "./api";
import AutomaticExamUpload from "./AutomaticExamUpload";
import SimpleResults from "./SimpleResults";
import WorkspaceSidebar from "./WorkspaceSidebar";

import BackupWorkspace from "./BackupWorkspace";
import RecoveryInspection from "./RecoveryInspection";
import { statusLabel } from "./workflow";

export default function App() {
  const [courses, setCourses] = useState<Course[]>([]);
  const [course, setCourse] = useState("");
  const [assignments, setAssignments] = useState<Assignment[]>([]);
  const [selected, setSelected] = useState("");
  const [detail, setDetail] = useState<Detail | null>(null);
  const [grades, setGrades] = useState<Grades | null>(null);
  const [tab, setTab] = useState("submissions");
  const [workspaceView, setWorkspaceView] = useState("assignment");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const selectedRef = useRef(selected);
  const courseRef = useRef(course);
  selectedRef.current = selected;
  courseRef.current = course;

  const perform = useCallback(async (action: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }, []);

  const refreshList = async () => {
    const rows = await api.json<Assignment[]>(
      `/assignments?course_id=${course}`,
    );
    if (courseRef.current === course) setAssignments(rows);
  };
  const refresh = async () => {
    if (selected) {
      const row = await api.json<Detail>(`/assignments/${selected}`);
      if (selectedRef.current === selected && courseRef.current === course) {
        if (
          !detail?.rubrics.some((r) => r.state === "APPROVED") &&
          row.rubrics.some((r) => r.state === "APPROVED")
        )
          setTab("submissions");
        setDetail(row);
        setGrades((current) => {
          const paper = row.submissions.find(
            (paper) => paper.id === current?.id,
          );
          return current && paper
            ? { ...current, pseudonym: paper.pseudonym }
            : current;
        });
      }
    }
    await refreshList();
  };

  useEffect(() => {
    void perform(async () => {
      const rows = await api.json<Course[]>("/courses");
      setCourses(rows);
    });
  }, [perform]);

  useEffect(() => {
    if (!course) return;
    let cancelled = false;
    void perform(async () => {
      const rows = await api.json<Assignment[]>(
        `/assignments?course_id=${course}`,
      );
      if (!cancelled) {
        setAssignments(rows);
        setDetail(null);
        setGrades(null);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [course, perform]);

  useEffect(() => {
    if (!selected) return;
    let cancelled = false;
    setDetail(null);
    setGrades(null);
    setTab("submissions");
    void perform(async () => {
      const row = await api.json<Detail>(`/assignments/${selected}`);
      if (!cancelled) {
        setDetail(row);
        setTab("submissions");
      }
    });
    return () => {
      cancelled = true;
    };
  }, [selected, perform]);

  const showGrades = async (identifier: string) => {
    const result = await api.json<Grades>(`/submissions/${identifier}/grades`);
    setGrades(result);
    setTab("review");
  };

  const reviewIndex =
    detail?.submissions.findIndex((s) => s.id === grades?.id) ?? -1;

  return (
    <div className="app">
      <a className="skip-link" href="#workspace">
        Skip to workspace
      </a>
      <header className="topbar">
        <div className="brand">
          <span className="brand-icon">A</span>AdaptiveGrade
        </div>
        <div className="mode">
          <span className="dot" />{" "}
          {detail?.recovery_read_only
            ? "Recovery copy · read-only"
            : (detail?.recovery_copy_id
                ? "Recovered workspace · "
                : "Local workspace · ") +
              (detail?.live_grading_enabled
                ? "AI testing enabled"
                : "Practice mode")}
        </div>
        <span className="avatar" aria-label="Demo instructor">
          DI
        </span>
      </header>
      <div className="layout">
        <aside>
          <WorkspaceSidebar
            courses={courses}
            course={course}
            assignments={assignments}
            selected={selected}
            busy={busy}
            readOnly={!!detail?.recovery_read_only}
            perform={perform}
            onCourses={setCourses}
            onAssignments={setAssignments}
            onCourse={(id) => {
              setCourse(id);
              setSelected("");
              setDetail(null);
              setGrades(null);
              setAssignments([]);
              setWorkspaceView("assignment");
            }}
            onSelect={(id) => {
              setSelected(id);
              setTab("submissions");
              setGrades(null);
              setWorkspaceView("assignment");
              if (!id) setDetail(null);
              else if (id === selected) void perform(refresh);
            }}
          />
          {course && (
            <>
              <details className="workspace-tools">
                <summary>Workspace tools</summary>
                <p className="fine-print">
                  Save a safety copy of your work, or recover a separate copy
                  when needed.
                </p>
                {detail?.local_backup_supported && (
                  <button
                    className="secondary backup-nav"
                    disabled={busy}
                    aria-pressed={workspaceView === "backups"}
                    onClick={() => setWorkspaceView("backups")}
                  >
                    Backups & recovery
                  </button>
                )}
              </details>
              <div className="sidebar-note">
                AI marks are proposals. Recheck any flagged questions.
              </div>
            </>
          )}
        </aside>
        <main id="workspace" tabIndex={-1}>
          {error && (
            <div className="alert error" role="alert">
              {error}
            </div>
          )}
          {notice && (
            <div className="alert success" role="status">
              {notice}
            </div>
          )}
          {busy && (
            <div className="progress" role="status">
              <span className="loading-spinner" aria-hidden="true" /> Working…
            </div>
          )}
          {detail?.recovery_copy_id && !detail.recovery_read_only && (
            <div className="alert warning" role="status">
              You are working in recovered copy{" "}
              {detail.recovery_copy_id.slice(0, 8)}. The original workspace is
              unchanged.
            </div>
          )}
          {workspaceView === "backups" && (
            <BackupWorkspace busy={busy} perform={perform} />
          )}
          {!detail && !busy && workspaceView !== "backups" && (
            <div className="empty">
              <h1>
                {course
                  ? courses.find((c) => c.id === course)?.title
                  : "Your courses"}
              </h1>
              <p>
                {course
                  ? "Select an assignment or exam, or add a new one from the sidebar."
                  : "Select a course to see its assignments and exams."}
              </p>
            </div>
          )}
          {detail &&
            workspaceView !== "backups" &&
            (detail.recovery_read_only ? (
              <RecoveryInspection
                detail={detail}
                grades={grades}
                busy={busy}
                openSubmission={(id) => void perform(() => showGrades(id))}
              />
            ) : (
              <>
                <div className="page-heading">
                  <div>
                    <h1>{detail.title}</h1>
                    <p className="muted">
                      {detail.rubrics.some((r) => r.state === "APPROVED")
                        ? `${Number(detail.max_points)} marks · `
                        : ""}
                      {detail.submissions.length}{" "}
                      {detail.submissions.length === 1
                        ? "submission"
                        : "submissions"}
                    </p>
                  </div>
                  <span className="badge">
                    {detail.status === "ARCHIVED"
                      ? "Archived"
                      : detail.rubrics.some((r) => r.state === "APPROVED")
                        ? "Marking scheme saved"
                        : "Upload marking scheme"}
                  </span>
                </div>
                {tab === "submissions" && (
                  <p className="guided-note">
                    Set up your rubric, then add papers. We handle the reading
                    and grading.
                  </p>
                )}
                <div
                  className="tabs"
                  role="tablist"
                  aria-label="Assignment workspace"
                >
                  {[
                    [
                      "submissions",
                      detail.kind === "exam"
                        ? "Grade exam"
                        : "Grade assignment",
                    ],
                    ["review", "Results"],
                  ].map(([id, label]) => (
                    <button
                      key={id}
                      role="tab"
                      id={`tab-${id}`}
                      aria-controls="assignment-panel"
                      aria-selected={tab === id}
                      tabIndex={tab === id ? 0 : -1}
                      onKeyDown={(e) => {
                        const tabs = Array.from(
                          e.currentTarget.parentElement!.querySelectorAll<HTMLButtonElement>(
                            '[role="tab"]',
                          ),
                        ).filter((button) => !button.disabled);
                        const current = tabs.indexOf(e.currentTarget);
                        const target =
                          e.key === "ArrowRight"
                            ? (current + 1) % tabs.length
                            : e.key === "ArrowLeft"
                              ? (current + tabs.length - 1) % tabs.length
                              : e.key === "Home"
                                ? 0
                                : e.key === "End"
                                  ? tabs.length - 1
                                  : -1;
                        if (target >= 0) {
                          e.preventDefault();
                          tabs[target].focus();
                          tabs[target].click();
                        }
                      }}
                      disabled={
                        busy ||
                        (id === "review" && detail.submissions.length === 0)
                      }
                      onClick={() => setTab(id)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                <div
                  role="tabpanel"
                  id="assignment-panel"
                  aria-labelledby={`tab-${tab}`}
                >
                  {tab === "submissions" && (
                    <AutomaticExamUpload
                      key={detail.id}
                      detail={detail}
                      busy={busy}
                      perform={perform}
                      refresh={refresh}
                      showGrades={showGrades}
                    />
                  )}
                  {tab === "review" && (
                    <>
                      <div className="row wrap">
                        <label>
                          Submission
                          <select
                            value={grades?.id ?? ""}
                            disabled={busy}
                            onChange={(e) =>
                              e.target.value
                                ? void perform(() => showGrades(e.target.value))
                                : setGrades(null)
                            }
                          >
                            <option value="">Select a submission</option>
                            {detail.submissions.map((s) => (
                              <option key={s.id} value={s.id}>
                                {s.pseudonym} · {statusLabel(s.status)}
                              </option>
                            ))}
                          </select>
                        </label>
                        <div
                          className="review-pagination"
                          aria-label="Submission navigation"
                        >
                          <button
                            className="secondary"
                            disabled={busy || reviewIndex <= 0}
                            onClick={() =>
                              void perform(() =>
                                showGrades(
                                  detail.submissions[reviewIndex - 1].id,
                                ),
                              )
                            }
                          >
                            ← Previous paper
                          </button>
                          <span className="muted">
                            {reviewIndex >= 0
                              ? `${reviewIndex + 1} of ${detail.submissions.length}`
                              : `${detail.submissions.length} papers`}
                          </span>
                          <button
                            className="secondary"
                            disabled={
                              busy ||
                              reviewIndex < 0 ||
                              reviewIndex >= detail.submissions.length - 1
                            }
                            onClick={() =>
                              void perform(() =>
                                showGrades(
                                  detail.submissions[reviewIndex + 1].id,
                                ),
                              )
                            }
                          >
                            Next paper →
                          </button>
                        </div>
                      </div>
                      <div className="approved-export">
                        <button
                          className="secondary"
                          disabled={
                            busy ||
                            !detail.submissions.some((s) =>
                              ["APPROVED", "EXPORTED"].includes(s.status),
                            )
                          }
                          onClick={() =>
                            void perform(async () => {
                              const blob = await api.approvedCSV(detail.id);
                              const url = URL.createObjectURL(blob);
                              const link = document.createElement("a");
                              link.href = url;
                              link.download = "approved-grades.csv";
                              link.click();
                              window.setTimeout(
                                () => URL.revokeObjectURL(url),
                                1000,
                              );
                            })
                          }
                        >
                          Download approved marks (CSV)
                        </button>
                        <span className="fine-print">
                          Only approved papers are included.
                        </span>
                      </div>
                      {grades ? (
                        <SimpleResults
                          grades={grades}
                          readOnly={detail.recovery_read_only}
                          busy={busy}
                          onApprove={() =>
                            void perform(async () => {
                              const updated = await api.json<Grades>(
                                `/submissions/${grades.id}/approve`,
                                "POST",
                                { expected_revision: grades.revision },
                              );
                              setGrades(updated);
                              await refresh();
                              setNotice(
                                "Marks approved. This paper is included in the CSV.",
                              );
                            })
                          }
                          onChange={(updated) => {
                            setGrades(updated);
                            void refresh().catch((e: unknown) =>
                              setError(
                                e instanceof Error
                                  ? e.message
                                  : "Could not refresh papers",
                              ),
                            );
                          }}
                        />
                      ) : (
                        <div className="empty small">
                          Choose a paper to see its marks.
                          {detail.submissions.length === 0 && (
                            <p>
                              <button
                                className="secondary"
                                disabled={busy}
                                onClick={() => setTab("submissions")}
                              >
                                Add papers first
                              </button>
                            </p>
                          )}
                        </div>
                      )}
                    </>
                  )}
                </div>
              </>
            ))}
        </main>
      </div>
      <footer>
        AdaptiveGrade · Local prototype{" "}
        <span>
          AI marks are proposals. Possible issues are listed in the results.
        </span>
      </footer>
    </div>
  );
}
