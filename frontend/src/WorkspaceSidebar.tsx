import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Assignment, Course } from "./api";

type Target = {
  id: string;
  title: string;
  revision?: number;
  resource: "courses" | "assignments";
};
type Action = {
  type: "create-course" | "create-assignment" | "rename" | "delete";
  target?: Target;
  kind?: "assignment" | "exam";
};
interface Props {
  courses: Course[];
  course: string;
  assignments: Assignment[];
  selected: string;
  busy: boolean;
  readOnly: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  onCourses: (rows: Course[]) => void;
  onCourse: (id: string) => void;
  onAssignments: (rows: Assignment[]) => void;
  onSelect: (id: string) => void;
}
export default function WorkspaceSidebar(p: Props) {
  const [action, setAction] = useState<Action | null>(null);
  const [name, setName] = useState("");
  const [dialogError, setDialogError] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const activeCourse = p.courses.find((c) => c.id === p.course);
  function open(next: Action) {
    setDialogError("");
    setName(next.type === "rename" ? next.target!.title : "");
    setAction(next);
  }
  useEffect(() => {
    if (!action) return;
    const previous = document.activeElement as HTMLElement | null;
    const panel = dialog.current!;
    panel.showModal();
    return () => {
      panel.close();
      previous?.focus();
    };
  }, [action]);
  const controls = (target: Target) =>
    !p.readOnly && (
      <details className="item-menu">
        <summary aria-label={`Options for ${target.title}`}>•••</summary>
        <div className="item-menu-actions">
          <button
            className="text-button"
            disabled={p.busy}
            onClick={() => open({ type: "rename", target })}
          >
            Rename
          </button>
          <button
            className="text-button danger-text"
            disabled={p.busy}
            onClick={() => open({ type: "delete", target })}
          >
            Delete
          </button>
        </div>
      </details>
    );
  const save = () =>
    void p.perform(async () => {
      if (!action) return;
      setDialogError("");
      try {
        if (action.type === "create-course") {
          const row = await api.json<Course>("/courses", "POST", {
            title: name.trim(),
          });
          p.onCourses([...p.courses, row]);
          p.onCourse(row.id);
        } else if (action.type === "create-assignment") {
          const row = await api.json<Assignment>("/assignments", "POST", {
            course_id: p.course,
            title: name.trim(),
            kind: action.kind,
            max_points: "100",
          });
          p.onAssignments([...p.assignments, row]);
          p.onSelect(row.id);
        } else {
          const target = action.target!;
          const path = `/${target.resource}/${target.id}`;
          if (action.type === "delete") {
            await api.json(path, "DELETE", {
              expected_revision: target.revision ?? 1,
              confirmed: true,
            });
            if (target.resource === "courses") {
              p.onCourses(p.courses.filter((c) => c.id !== target.id));
              if (p.course === target.id) p.onCourse("");
            } else {
              p.onAssignments(p.assignments.filter((a) => a.id !== target.id));
              if (p.selected === target.id) p.onSelect("");
            }
          } else {
            const row = await api.json<Course & Assignment>(path, "PATCH", {
              title: name.trim(),
              expected_revision: target.revision ?? 1,
            });
            if (target.resource === "courses")
              p.onCourses(p.courses.map((c) => (c.id === row.id ? row : c)));
            else {
              p.onAssignments(
                p.assignments.map((a) => (a.id === row.id ? row : a)),
              );
              if (p.selected === row.id) p.onSelect(row.id);
            }
          }
        }
        setAction(null);
      } catch (error) {
        setDialogError(
          error instanceof Error
            ? error.message
            : "Could not save. Please try again.",
        );
      }
    });
  return (
    <>
      {!activeCourse ? (
        <>
          <h2 className="sidebar-heading">Courses</h2>
          <nav aria-label="Courses" className="course-list">
            {p.courses.map((c) => (
              <div className="sidebar-item" key={c.id}>
                <button
                  className="assignment-link"
                  disabled={p.busy}
                  onClick={() => p.onCourse(c.id)}
                >
                  <strong>{c.title}</strong>
                </button>
                {controls({ ...c, resource: "courses" })}
              </div>
            ))}
          </nav>
          {!p.courses.length && !p.busy && (
            <p className="muted">Your courses will appear here.</p>
          )}
          {!p.readOnly && (
            <button
              className="secondary sidebar-add"
              disabled={p.busy}
              onClick={() => open({ type: "create-course" })}
            >
              ＋ Add a course
            </button>
          )}
        </>
      ) : (
        <>
          <button
            className="text-button back-courses"
            disabled={p.busy}
            onClick={() => p.onCourse("")}
          >
            ← All courses
          </button>
          <div className="sidebar-item course-heading">
            <h2 className="sidebar-heading">{activeCourse.title}</h2>
            {controls({ ...activeCourse, resource: "courses" })}
          </div>
          {(["assignment", "exam"] as const).map((kind) => (
            <section className="sidebar-group" key={kind}>
              <div className="section-label">
                {kind === "exam" ? "Exams" : "Assignments"}
              </div>
              {!p.readOnly && (
                <button
                  className="secondary sidebar-add"
                  disabled={p.busy}
                  onClick={() => open({ type: "create-assignment", kind })}
                >
                  ＋ Add {kind === "exam" ? "an exam" : "an assignment"}
                </button>
              )}
              <nav aria-label={kind === "exam" ? "Exams" : "Assignments"}>
                {p.assignments
                  .filter((a) => (a.kind ?? "assignment") === kind)
                  .map((a) => (
                    <div className="sidebar-item" key={a.id}>
                      <button
                        className={`assignment-link ${p.selected === a.id ? "active" : ""}`}
                        disabled={p.busy}
                        aria-current={p.selected === a.id ? "page" : undefined}
                        onClick={() => p.onSelect(a.id)}
                      >
                        <strong>{a.title}</strong>
                        {a.status !== "DRAFT" && (
                          <small>{Number(a.max_points)} marks</small>
                        )}
                      </button>
                      {controls({ ...a, resource: "assignments" })}
                    </div>
                  ))}
              </nav>
            </section>
          ))}
        </>
      )}
      {action && (
        <dialog
          ref={dialog}
          className="workspace-dialog"
          aria-labelledby="manage-title"
          onCancel={(e) => {
            if (p.busy) e.preventDefault();
            else setAction(null);
          }}
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              save();
            }}
          >
            <h2 id="manage-title">
              {action.type === "delete"
                ? `Delete “${action.target!.title}”?`
                : action.type === "rename"
                  ? "Rename"
                  : action.type === "create-course"
                    ? "Add a course"
                    : `Add ${action.kind === "exam" ? "an exam" : "an assignment"}`}
            </h2>
            {action.type === "delete" ? (
              <>
                <p>
                  {action.target!.resource === "courses"
                    ? "This course and all its assignments and exams will be removed from your workspace."
                    : "This assignment or exam and its papers will be removed from your workspace."}
                </p>
                <p className="fine-print">
                  Saved grading history and cost records are retained. This
                  cannot be undone here.
                </p>
              </>
            ) : (
              <label>
                {action.type === "create-course" ? "Course name" : "Name"}
                <input
                  autoFocus
                  required
                  maxLength={200}
                  value={name}
                  disabled={p.busy}
                  onChange={(e) => setName(e.target.value)}
                />
              </label>
            )}
            {dialogError && (
              <p className="alert error" role="alert">
                {dialogError}
              </p>
            )}
            <div className="dialog-actions">
              <button
                type="button"
                className="secondary"
                disabled={p.busy}
                onClick={() => setAction(null)}
              >
                Cancel
              </button>
              <button
                className={action.type === "delete" ? "danger-button" : ""}
                disabled={p.busy || (action.type !== "delete" && !name.trim())}
              >
                {p.busy
                  ? "Saving…"
                  : action.type === "delete"
                    ? "Delete"
                    : action.type === "rename"
                      ? "Save name"
                      : "Create"}
              </button>
            </div>
          </form>
        </dialog>
      )}
    </>
  );
}
