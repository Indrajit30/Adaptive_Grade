import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import SimpleResults from "./SimpleResults";
import type { Grades } from "./api";

it("shows partial marks and a short recheck notice without intervention forms", () => {
  const grades = {
    pseudonym: "Paper 1",
    status: "REVIEW_REQUIRED",
    total: null,
    max_points: "10",
    provisional_points: "4",
    unresolved_maximum: "4",
    cost: { known_cost_usd: "0.0231", held_cost_usd: "0.01" },
    questions: [
      {
        question_id: "Q1",
        points: null,
        max_points: "6",
        resolved_points: "0",
        unresolved_maximum: "4",
        review: { id: "review" },
        criteria: [],
      },
      {
        question_id: "Q2",
        points: "4",
        max_points: "4",
        review: null,
        criteria: [],
      },
    ],
  } as unknown as Grades;
  render(<SimpleResults grades={grades} />);
  expect(screen.getByText("Q1 require rechecking.")).toBeInTheDocument();
  expect(screen.getByText("4 marks assessed")).toBeInTheDocument();
  expect(screen.getByText(/4 marks have not been graded/)).toBeInTheDocument();
  expect(screen.queryByText(/US\$/)).not.toBeInTheDocument();
  expect(screen.getByText("0 assessed · 4 pending")).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.getByText("Review needed")).toBeVisible();
});

it("shows a processing failure instead of a zero score or a recheck-everything message", () => {
  render(
    <SimpleResults
      grades={
        {
          pseudonym: "Paper 1",
          status: "FAILED",
          total: null,
          max_points: "100",
          provisional_points: "0",
          unresolved_maximum: "100",
          questions: [
            {
              question_id: "Q1",
              points: null,
              max_points: "100",
              criteria: [],
              review: null,
            },
          ],
        } as unknown as Grades
      }
    />,
  );
  expect(screen.getByText("Grading failed")).toBeInTheDocument();
  expect(screen.getByText(/This is not a score of zero/)).toBeInTheDocument();
  expect(screen.queryByText("0 marks assessed")).not.toBeInTheDocument();
  expect(screen.queryByText("Q1 require rechecking.")).not.toBeInTheDocument();
});

it("hides cost and model details even on failed results", () => {
  const grades = {
    id: "paper",
    pseudonym: "Paper 1",
    status: "FAILED",
    total: null,
    max_points: "10",
    cost: {
      known_cost_usd: "0",
      held_cost_usd: "0",
      by_model: [
        {
          model: "gpt-6-luna",
          known_cost_usd: "0",
          held_cost_usd: "0",
          calls: 0,
        },
      ],
    },
    questions: [],
  } as unknown as Grades;
  render(<SimpleResults grades={grades} />);
  expect(screen.getByText("No usable marks were saved.")).toBeInTheDocument();
  expect(screen.queryByText("Cost by model")).not.toBeInTheDocument();
  expect(screen.queryByText("gpt-6-luna:")).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("offers approval only for complete, resolved results and shows saved approval", async () => {
  const onApprove = (await import("vitest")).vi.fn();
  const grades = {
    id: "paper",
    pseudonym: "Student.pdf",
    status: "READY_FOR_APPROVAL",
    total: "2",
    max_points: "2",
    questions: [
      {
        question_id: "Q1",
        points: "2",
        max_points: "2",
        criteria: [],
        review: null,
      },
    ],
  } as unknown as Grades;
  const view = render(<SimpleResults grades={grades} onApprove={onApprove} />);
  screen.getByRole("button", { name: "Approve marks" }).click();
  expect(onApprove).toHaveBeenCalledOnce();
  view.rerender(
    <SimpleResults
      grades={{
        ...grades,
        status: "REVIEW_REQUIRED",
        questions: [
          {
            ...grades.questions[0],
            review: { id: "review", revision: 1, reason: "Check" },
          },
        ],
      }}
      onApprove={onApprove}
    />,
  );
  expect(screen.getByRole("button", { name: "Approve marks" })).toBeDisabled();
  view.rerender(
    <SimpleResults
      grades={{ ...grades, status: "APPROVED" }}
      onApprove={onApprove}
    />,
  );
  expect(screen.getByText("Approved")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Approve marks" }),
  ).not.toBeInTheDocument();
  view.rerender(
    <SimpleResults grades={grades} onApprove={onApprove} readOnly />,
  );
  expect(
    screen.queryByRole("button", { name: "Approve marks" }),
  ).not.toBeInTheDocument();
});
