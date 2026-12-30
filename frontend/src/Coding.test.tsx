import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import AutomaticExamUpload from "./AutomaticExamUpload";
import QuestionBreakdown from "./QuestionBreakdown";
import { api } from "./api";
import type { Detail, QuestionGrade } from "./api";

const question = {
  id: "Q1",
  type: "text",
  prompt: "Read two numbers and print their sum.",
  max_points: "4",
  criteria: [
    {
      id: "method",
      description: "Correct method",
      max_points: "2",
      increment: "0.5",
    },
    {
      id: "output",
      description: "Correct output",
      max_points: "2",
      increment: "0.5",
    },
  ],
};
const detail = {
  id: "assignment",
  kind: "assignment",
  max_points: "4",
  revision: 1,
  budget_limit_usd: "1",
  run_budget_limit_usd: "1",
  visual_grading_supported: true,
  rubrics: [
    {
      id: "rubric",
      state: "APPROVED",
      version_no: 1,
      rubric: { max_points: "4", questions: [question] },
    },
  ],
} as unknown as Detail;
const job = {
  id: "code-job",
  document_id: "doc",
  pseudonym: "Paper 1",
  status: "QUEUED",
  submission_id: null,
  known_cost_usd: "0",
  held_cost_usd: "0",
};
afterEach(() => vi.restoreAllMocks());

it.each(["assignment", "exam"] as const)(
  "offers coding for an %s and sends code and explicit test criteria without OCR",
  async (kind) => {
    const user = userEvent.setup();
    const json = vi
      .spyOn(api, "json")
      .mockImplementation(async (path, method) => {
        if (path === "/coding/status") return { runner_available: true };
        if (path.includes("/coding-tests")) return { tests: [] };
        if (path.endsWith("/automatic-exams")) return [];
        if (path.endsWith("/coding-papers") && method === "POST") return job;
        throw new Error(`Unexpected request ${path}`);
      });
    const upload = vi.spyOn(api, "uploadDocument");
    render(
      <AutomaticExamUpload
        detail={{ ...detail, kind }}
        busy={false}
        perform={async (task) => task()}
        refresh={async () => {}}
        showGrades={async () => {}}
      />,
    );
    await user.click(screen.getByRole("radio", { name: /Coding/ }));
    expect(
      screen.queryByLabelText("Handwritten paper PDF"),
    ).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Typed paper PDF")).not.toBeInTheDocument();
    await user.type(
      screen.getByLabelText("Python code for Q1"),
      "print(sum(map(int, input().split())))",
    );
    await user.click(screen.getByText(/^Input\/output tests \(optional\)/));
    expect(
      await screen.findByText(/Isolated Python runner ready/),
    ).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Add test group" }));
    await user.selectOptions(
      screen.getByLabelText("Criterion for test group 1"),
      "Q1:output",
    );
    await user.type(screen.getByLabelText("Input 1.1"), "2 3");
    await user.type(screen.getByLabelText("Expected output 1.1"), "5");
    await user.click(
      screen.getByRole("button", {
        name: kind === "exam" ? "Grade exam" : "Grade assignment",
      }),
    );
    await waitFor(() =>
      expect(json).toHaveBeenCalledWith(
        "/assignments/assignment/coding-papers",
        "POST",
        expect.objectContaining({
          language: "python",
          rubric_version_id: "rubric",
          tests_authorized: true,
          answers: [
            {
              question_id: "Q1",
              code: "print(sum(map(int, input().split())))",
            },
          ],
          tests: [
            {
              question_id: "Q1",
              criterion_id: "output",
              cases: [{ stdin: "2 3", expected_stdout: "5" }],
            },
          ],
        }),
      ),
    );
    expect(upload).not.toHaveBeenCalled();
  },
);

it("reuses saved tests for the pinned rubric and explains an unavailable runner without disabling code review", async () => {
  const user = userEvent.setup();
  vi.spyOn(api, "json").mockImplementation(async (path) =>
    path === "/coding/status"
      ? { runner_available: false }
      : path.includes("coding-tests")
        ? {
            tests: [
              {
                question_id: "Q1",
                criterion_id: "output",
                cases: [{ stdin: "1 2", expected_stdout: "3" }],
              },
            ],
          }
        : [],
  );
  render(
    <AutomaticExamUpload
      detail={detail}
      busy={false}
      perform={async (task) => task()}
      refresh={async () => {}}
      showGrades={async () => {}}
    />,
  );
  await user.click(screen.getByRole("radio", { name: /Coding/ }));
  await user.click(screen.getByText(/^Input\/output tests \(optional\)/));
  expect(await screen.findByText(/runner is unavailable/)).toBeVisible();
  expect(await screen.findByLabelText("Expected output 1.1")).toHaveValue("3");
  await user.type(screen.getByLabelText("Python code for Q1"), "print(3)");
  expect(
    screen.getByRole("button", { name: "Grade assignment" }),
  ).toBeEnabled();
});

it("shows saved source and test status without claiming unrun code executed", () => {
  render(
    <QuestionBreakdown
      question={
        {
          question_id: "Q1",
          answer_text: "print(3)",
          max_points: "4",
          points: null,
          approved_context: question,
          source: { document_id: "doc", kind: "code" },
          coding: {
            language: "python",
            execution: "not_run",
            tests: [
              {
                criterion_id: "output",
                passed: 0,
                total: 1,
                status: "not_run",
                outcomes: [{ status: "unavailable" }],
              },
            ],
          },
          criteria: [
            {
              id: "output",
              points: null,
              maximum_marks: "2",
              description: "Correct output",
              evidence: [],
              reason:
                "Tests were not run; the isolated runner was unavailable.",
            },
          ],
        } as unknown as QuestionGrade
      }
      onClose={vi.fn()}
    />,
  );
  expect(screen.getByText("print(3)")).toBeVisible();
  expect(
    screen.getByText(/No successful test execution was recorded/),
  ).toBeVisible();
  expect(screen.getByText(/Tests not run — runner unavailable/)).toBeVisible();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
});
