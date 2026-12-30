import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "./api";
import type { Grades, QuestionGrade } from "./api";
import SimpleResults from "./SimpleResults";
import QuestionBreakdown from "./QuestionBreakdown";

afterEach(() => vi.restoreAllMocks());

function question(): QuestionGrade {
  return {
    question_id: "Q1",
    points: "3",
    max_points: "5",
    review: null,
    answer_text: "Student answer",
    state: "VALIDATED",
    criteria: [
      {
        id: "a",
        points: "2",
        maximum_marks: "2",
        description: "(a) Method",
        reason: "The method and substitution are correct.",
        evidence: [],
      },
      {
        id: "b",
        points: "1",
        maximum_marks: "3",
        description: "(b) Conclusion",
        reason:
          "The conclusion omits the population and context, losing two marks.",
        evidence: [],
      },
    ],
    approved_context: {
      prompt: "Explain the result.",
      reference_answer:
        "A conclusion must name the population and describe the result in context.",
      criteria: [],
    },
  } as unknown as QuestionGrade;
}

it("opens saved breakdowns for unflagged graded questions and closes without any API calls", async () => {
  const user = userEvent.setup();
  const request = vi.spyOn(api, "json");
  const second = { ...question(), question_id: "Q2" };
  render(
    <SimpleResults
      grades={
        {
          id: "paper",
          pseudonym: "Paper 1",
          status: "READY_FOR_APPROVAL",
          total: "6",
          max_points: "10",
          cost: { known_cost_usd: "0.47", held_cost_usd: "0" },
          questions: [question(), second],
        } as unknown as Grades
      }
    />,
  );
  expect(
    screen.queryByRole("region", { name: "Q1 marking breakdown" }),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "View breakdown Q1" }));
  expect(
    screen.getByRole("heading", { name: "Q1 marking breakdown" }),
  ).toHaveFocus();
  expect(screen.getByText("1 / 3")).toHaveClass("score-badge--partial");
  expect(
    screen.getByText(/conclusion omits the population and context/),
  ).toBeVisible();
  expect(
    screen.queryByText("Full marks — no marks deducted."),
  ).not.toBeInTheDocument();
  expect(screen.getByText("2 / 2")).toHaveClass("score-badge--full");
  expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  await user.click(screen.getByText("Marking scheme", { selector: "summary" }));
  expect(
    screen.getByText(/A conclusion must name the population/),
  ).toBeVisible();
  expect(screen.getAllByText("Student answer")[0]).toBeVisible();
  await user.click(screen.getByRole("button", { name: "View breakdown Q2" }));
  expect(
    screen.getByRole("heading", { name: "Q2 marking breakdown" }),
  ).toBeVisible();
  expect(
    screen.queryByRole("heading", { name: "Q1 marking breakdown" }),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Close" }));
  expect(
    screen.getByRole("button", { name: "View breakdown Q2" }),
  ).toHaveFocus();
  expect(screen.queryByText(/US\$/)).not.toBeInTheDocument();
  expect(request).not.toHaveBeenCalled();
});

it("distinguishes zero marks from pending grading and calculates fractional deductions correctly", () => {
  const q = question();
  q.points = null;
  q.resolved_points = "0.1";
  q.criteria = [
    { ...q.criteria[0], points: "0", maximum_marks: "2" },
    { ...q.criteria[1], points: null, reason: "BUDGET_LIMIT" },
    { ...q.criteria[0], id: "c", points: "0.1", maximum_marks: "0.3" },
  ];
  render(<QuestionBreakdown question={q} onClose={vi.fn()} />);
  expect(screen.getByText("0 / 2")).toBeVisible();
  expect(screen.getByText("0 / 2")).toHaveClass("score-badge--zero");
  expect(screen.getByText("0.1 / 0.3")).toHaveClass("score-badge--partial");
  expect(screen.getByText("Not graded")).toBeVisible();
  expect(
    screen.getByText("This part has not been fully assessed."),
  ).toBeVisible();
  expect(screen.queryByText("BUDGET_LIMIT")).not.toBeInTheDocument();
});

it("shows the current reviewer's explanation and handles missing explanations honestly", () => {
  const q = question();
  q.criteria[0] = {
    ...q.criteria[0],
    reason: "Corrected the earlier deduction after checking the source.",
    assessment: { manual_override: true } as unknown as NonNullable<
      QuestionGrade["criteria"][number]["assessment"]
    >,
  };
  q.criteria[1].reason = "";
  render(<QuestionBreakdown question={q} onClose={vi.fn()} />);
  const parts = screen.getAllByRole("article");
  expect(within(parts[0]).getByText("Reviewer’s explanation:")).toBeVisible();
  expect(
    within(parts[0]).getByText(/Corrected the earlier deduction/),
  ).toBeVisible();
  expect(
    within(parts[1]).getByText(/No specific explanation was saved/),
  ).toBeVisible();
});

it("keeps Recheck and View breakdown available independently on flagged results", async () => {
  const q = question();
  q.review = { id: "review", revision: 1, reason: "Needs checking" };
  const user = userEvent.setup();
  render(
    <SimpleResults
      grades={
        {
          id: "paper",
          status: "REVIEW_REQUIRED",
          total: "3",
          max_points: "5",
          questions: [q],
        } as unknown as Grades
      }
    />,
  );
  expect(
    screen.queryByRole("button", { name: "Recheck Q1" }),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "View breakdown Q1" }));
  await user.click(screen.getByRole("button", { name: "Recheck Q1" }));
  expect(
    screen.getByRole("region", { name: "Recheck Q1" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("region", { name: "Q1 marking breakdown" }),
  ).toBeInTheDocument();
});
