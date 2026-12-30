import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import Submissions from "./Submissions";
import { api } from "./api";
import type { Detail } from "./api";

const details = (): Detail => ({
  id: "assignment",
  course_id: "course",
  title: "Synthetic quiz",
  status: "APPROVED",
  max_points: "4",
  budget_limit_usd: "1",
  live_grading_enabled: false,
  rubrics: [
    {
      id: "v2",
      version_no: 2,
      state: "APPROVED",
      revision: 1,
      rubric: {
        max_points: "4",
        questions: [
          {
            id: "Q1",
            type: "text",
            max_points: "4",
            criteria: [
              { id: "c1", description: "Explanation", max_points: "4" },
            ],
          },
        ],
      },
    },
    {
      id: "v1",
      version_no: 1,
      state: "APPROVED",
      revision: 1,
      rubric: { max_points: "4", questions: [] },
    },
  ],
  submissions: [
    {
      id: "a",
      pseudonym: "Alice",
      status: "READY",
      revision: 1,
      rubric_version_id: "v2",
    },
    {
      id: "b",
      pseudonym: "Bob",
      status: "FAILED",
      revision: 1,
      rubric_version_id: "v2",
    },
    {
      id: "c",
      pseudonym: "Chris",
      status: "READY",
      revision: 1,
      rubric_version_id: "v1",
    },
    {
      id: "d",
      pseudonym: "Dana",
      status: "REVIEW_REQUIRED",
      revision: 1,
      rubric_version_id: "v2",
    },
  ],
});
function setup(value = details()) {
  const props = {
    detail: value,
    sample: { pseudonym: "demo", answers: [] },
    busy: false,
    perform: async (task: () => Promise<void>) => task(),
    refresh: vi.fn(async () => {}),
    showGrades: vi.fn(async () => {}),
    onRun: vi.fn(async () => {}),
  };
  return { ...render(<Submissions {...props} />), props };
}
afterEach(() => vi.restoreAllMocks());

it("bulk-selects only compatible papers and sends exactly that selection", async () => {
  const request = vi
    .spyOn(api, "json")
    .mockResolvedValue({ id: "run", submission_ids: ["a", "b"] });
  const user = userEvent.setup();
  setup();
  await user.click(screen.getByRole("button", { name: "Select ready papers" }));
  expect(screen.getByRole("checkbox", { name: "Select Alice" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Select Bob" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Select Chris" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "Select Dana" })).toBeDisabled();
  await user.type(screen.getByLabelText("Find a student"), "Chris");
  expect(
    screen.getByText("2 selected (includes hidden papers)"),
  ).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Grade selected (2)" }));
  expect(request).toHaveBeenCalledWith(
    "/assignments/assignment/runs",
    "POST",
    expect.objectContaining({
      rubric_version_id: "v2",
      submission_ids: ["a", "b"],
      provider: "fake",
    }),
  );
});

it("filters statuses and pseudonyms, clears empty searches and refreshes the list", async () => {
  const user = userEvent.setup();
  const { props } = setup();
  await user.selectOptions(screen.getByLabelText("Paper status"), "review");
  expect(screen.getByText("Dana")).toBeInTheDocument();
  expect(screen.queryByText("Alice")).not.toBeInTheDocument();
  await user.type(screen.getByLabelText("Find a student"), "nobody");
  await user.click(screen.getByRole("button", { name: "Clear filters" }));
  expect(screen.getByText("Alice")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Refresh list" }));
  expect(props.refresh).toHaveBeenCalledOnce();
});

it("allows pasting immediately and preserves an explicitly ambiguous answer status", async () => {
  const request = vi.spyOn(api, "json").mockResolvedValue({ id: "saved" });
  const user = userEvent.setup();
  const value = details();
  value.submissions = [];
  setup(value);
  await user.click(screen.getByRole("button", { name: /Paste Answers/ }));
  const answer = screen.getByLabelText("Q1 answer");
  expect(answer).toBeEnabled();
  await user.type(answer, "An explanation");
  expect(screen.getByLabelText("Q1 answer status")).toHaveValue("answered");
  await user.selectOptions(
    screen.getByLabelText("Q1 answer status"),
    "ambiguous",
  );
  await user.type(answer, "?");
  expect(screen.getByLabelText("Q1 answer status")).toHaveValue("ambiguous");
  await user.type(screen.getByLabelText("Student label"), "typed-student");
  await user.click(screen.getByRole("button", { name: "Add submission" }));
  await screen.findByText(/Answers saved for typed-student/);
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(
      "/assignments/assignment/submissions",
      "POST",
      expect.objectContaining({
        answers: [
          { question_id: "Q1", status: "ambiguous", text: "An explanation?" },
        ],
      }),
    ),
  );
});

it("resumes a cancelled background paper from its saved run instead of creating another", async () => {
  const value = details();
  value.background_grading_supported = true;
  value.submissions = [
    { ...value.submissions[0], grading_run_id: "saved-run" },
  ];
  const request = vi.spyOn(api, "json").mockImplementation(async (path) => {
    if (path === "/assignments/assignment/grading-runs")
      return [
        { id: "saved-run", created_at: "2026-12-24T00:00:00Z" },
        { id: "other", created_at: "2026-12-23T00:00:00Z" },
      ];
    if (path === "/runs/other")
      return {
        id: "other",
        revision: 1,
        status: "CANCELLED",
        jobs: [],
        counts: {},
        finished: 0,
        worker_enabled: true,
      };
    if (path === "/runs/saved-run")
      return {
        id: "saved-run",
        revision: 1,
        status: "CANCELLED",
        counts: { CANCELLED: 1 },
        finished: 1,
        worker_enabled: true,
        jobs: [
          {
            id: "job",
            submission_id: "a",
            pseudonym: "Alice",
            status: "CANCELLED",
            submission_status: "READY",
            revision: 2,
            attempt_count: 0,
          },
        ],
      };
    throw new Error(`Unexpected ${path}`);
  });
  const user = userEvent.setup();
  setup(value);
  expect(screen.getByRole("checkbox", { name: "Select Alice" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Resume grading" }));
  await screen.findByRole("button", { name: "Retry grading: Alice" });
  await user.click(screen.getByText("Earlier grading sessions"));
  await user.selectOptions(
    screen.getByLabelText("Saved grading session"),
    "other",
  );
  await waitFor(() =>
    expect(
      screen.queryByRole("button", { name: "Retry grading: Alice" }),
    ).not.toBeInTheDocument(),
  );
  await user.click(screen.getByRole("button", { name: "Resume grading" }));
  await screen.findByRole("button", { name: "Retry grading: Alice" });
  expect(request.mock.calls.some(([, method]) => method === "POST")).toBe(
    false,
  );
});

it("starts with three clear input choices and hides unused progress and grading controls", () => {
  const value = details();
  value.submissions = [];
  setup(value);
  expect(screen.getByRole("button", { name: /Paste Answers/ })).toBeVisible();
  expect(
    screen.getByRole("button", { name: /PDF, image or DOCX/ }),
  ).toBeVisible();
  expect(screen.queryByLabelText("Q1 answer")).not.toBeInTheDocument();
  expect(screen.queryByText("Grading progress")).not.toBeInTheDocument();
  expect(screen.queryByText("Student papers")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Grading mode")).not.toBeInTheDocument();
});

it("defaults live testing to AI grading but requires both acknowledgements before a request", async () => {
  const request = vi.spyOn(api, "json").mockResolvedValue([]);
  const value = details();
  value.live_grading_enabled = true;
  const user = userEvent.setup();
  setup(value);
  await user.click(screen.getByText("Grading options"));
  expect(screen.getByLabelText("Grading mode")).toHaveValue("openai");
  await user.click(screen.getByLabelText("Select Alice"));
  const grade = screen.getByRole("button", { name: "Grade selected (1)" });
  expect(grade).toBeDisabled();
  await user.click(screen.getByLabelText(/I authorize paid AI grading/));
  expect(grade).toBeDisabled();
  await user.click(screen.getByLabelText(/This material is synthetic/));
  expect(grade).toBeEnabled();
  expect(request.mock.calls.some(([, method]) => method === "POST")).toBe(
    false,
  );
});

it("opens a prepared answer revision directly and keeps a second paid paper reading off the main path", async () => {
  const request = vi.spyOn(api, "json").mockImplementation(async (path) => {
    if (path === "/documents/prepared-copy")
      return {
        id: "prepared-copy",
        revision: 1,
        state: "MAPPING_REQUIRED",
        sha256: "a".repeat(64),
        rubric_version_id: "v2",
        answer_revision_of: "original",
        extraction: {
          pages: [
            {
              number: 1,
              width: 600,
              height: 800,
              rotation: 0,
              text: "",
              lines: [],
              flags: [],
            },
          ],
          flags: [],
        },
        mapping_flags: [],
        suggested_answers: [
          { question_id: "Q1", status: "ambiguous", ranges: [] },
        ],
        questions: [{ id: "Q1", max_points: "4" }],
        submission_id: null,
        vision_enabled: true,
        transcription_supported: true,
        reading_suggestions: [],
        checked_readings: [],
      };
    return [];
  });
  const value = details();
  value.submissions = [];
  render(
    <Submissions
      detail={value}
      sample={{ pseudonym: "demo", answers: [] }}
      busy={false}
      perform={async (task) => task()}
      refresh={async () => {}}
      showGrades={async () => {}}
      onRun={async () => {}}
      preparedDocument={{
        id: "prepared-copy",
        pseudonym: "existing-student-label",
      }}
    />,
  );
  await screen.findByText("Saved readings loaded — check them before grading");
  expect(screen.getByLabelText("Student label")).toHaveValue(
    "existing-student-label",
  );
  expect(
    screen.queryByRole("button", { name: "Read paper" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Add paper for grading" }),
  ).toBeDisabled();
  expect(
    request.mock.calls.every(([, method]) => !method || method === "GET"),
  ).toBe(true);
});

it("defaults to automatic exam grading and keeps manual mapping and bulk grading out of the main flow", async () => {
  vi.spyOn(api, "json").mockResolvedValue([]);
  const value = details();
  value.automatic_grading_supported = true;
  value.live_grading_enabled = true;
  setup(value);
  expect(
    screen.getByRole("radio", { name: /Handwritten/ }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Grade exam" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Select ready papers" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Add paper for grading" }),
  ).not.toBeInTheDocument();
  expect(
    screen
      .getByText("Manual mapping and page adjustments (optional)")
      .closest("details"),
  ).not.toHaveAttribute("open");
});
