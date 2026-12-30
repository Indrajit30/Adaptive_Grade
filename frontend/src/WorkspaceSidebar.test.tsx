import { useState } from "react";
import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import WorkspaceSidebar from "./WorkspaceSidebar";
import { api } from "./api";
import type { Assignment, Course } from "./api";

afterEach(() => vi.restoreAllMocks());
const assessment = {
  id: "exam",
  title: "Final",
  kind: "exam",
  revision: 3,
  status: "APPROVED",
  max_points: "100",
} as Assignment;
function Harness({ inside = true }: { inside?: boolean }) {
  const [courses, setCourses] = useState<Course[]>([
    { id: "course", title: "Statistics", revision: 2 },
  ]);
  const [course, setCourse] = useState(inside ? "course" : "");
  const [assignments, setAssignments] = useState([assessment]);
  const [selected, setSelected] = useState("exam");
  const [error, setError] = useState("");
  return (
    <>
      <WorkspaceSidebar
        courses={courses}
        course={course}
        assignments={assignments}
        selected={selected}
        busy={false}
        readOnly={false}
        perform={async (task) => {
          try {
            await task();
          } catch (e) {
            setError(String(e));
          }
        }}
        onCourses={setCourses}
        onCourse={setCourse}
        onAssignments={setAssignments}
        onSelect={setSelected}
      />
      {error && <p role="alert">{error}</p>}
    </>
  );
}
it("cancels deletion without a request, then confirms deletion with the current revision", async () => {
  const user = userEvent.setup();
  const json = vi.spyOn(api, "json").mockResolvedValue({ deleted: true });
  render(<Harness />);
  await user.click(screen.getByLabelText("Options for Final"));
  await user.click(
    within(screen.getByLabelText("Options for Final").parentElement!).getByRole(
      "button",
      { name: "Delete" },
    ),
  );
  let dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("Delete “Final”?");
  await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(json).not.toHaveBeenCalled();
  await user.click(
    within(screen.getByLabelText("Options for Final").parentElement!).getByRole(
      "button",
      { name: "Delete" },
    ),
  );
  dialog = await screen.findByRole("dialog");
  await user.click(within(dialog).getByRole("button", { name: "Delete" }));
  await waitFor(() =>
    expect(
      screen.queryByRole("button", { name: /Final/ }),
    ).not.toBeInTheDocument(),
  );
  expect(json).toHaveBeenCalledWith("/assignments/exam", "DELETE", {
    expected_revision: 3,
    confirmed: true,
  });
});
it("renames a course and preserves its selected assignments", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockResolvedValue({ id: "course", title: "Statistics II", revision: 3 });
  render(<Harness />);
  await user.click(screen.getByLabelText("Options for Statistics"));
  await user.click(
    within(
      screen.getByLabelText("Options for Statistics").parentElement!,
    ).getByRole("button", { name: "Rename" }),
  );
  const dialog = await screen.findByRole("dialog");
  const input = within(dialog).getByRole("textbox");
  await user.clear(input);
  await user.type(input, "Statistics II");
  await user.click(within(dialog).getByRole("button", { name: "Save name" }));
  expect(
    await screen.findByRole("heading", { name: "Statistics II" }),
  ).toBeVisible();
  expect(screen.getByRole("button", { name: /Final/ })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(json).toHaveBeenCalledWith("/courses/course", "PATCH", {
    title: "Statistics II",
    expected_revision: 2,
  });
});
it("creates an exam in its own category and asks for marks later", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockResolvedValue({ ...assessment, id: "midterm", title: "Midterm" });
  render(<Harness />);
  await user.click(screen.getByRole("button", { name: /Add an exam/ }));
  const dialog = await screen.findByRole("dialog");
  expect(
    within(dialog).queryByLabelText("Total marks"),
  ).not.toBeInTheDocument();
  await user.type(within(dialog).getByRole("textbox"), "Midterm");
  await user.click(within(dialog).getByRole("button", { name: "Create" }));
  expect(
    await within(screen.getByRole("navigation", { name: "Exams" })).findByRole(
      "button",
      { name: /Midterm/ },
    ),
  ).toBeVisible();
  expect(json).toHaveBeenCalledWith(
    "/assignments",
    "POST",
    expect.objectContaining({
      course_id: "course",
      kind: "exam",
      title: "Midterm",
    }),
  );
});
it("confirms a course deletion including all its assignments and returns to courses", async () => {
  const user = userEvent.setup();
  vi.spyOn(api, "json").mockResolvedValue({ deleted: true });
  render(<Harness />);
  await user.click(screen.getByLabelText("Options for Statistics"));
  await user.click(
    within(
      screen.getByLabelText("Options for Statistics").parentElement!,
    ).getByRole("button", { name: "Delete" }),
  );
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("all its assignments and exams");
  await user.click(within(dialog).getByRole("button", { name: "Delete" }));
  expect(await screen.findByRole("heading", { name: "Courses" })).toBeVisible();
  expect(
    screen.queryByRole("navigation", { name: "Exams" }),
  ).not.toBeInTheDocument();
});
