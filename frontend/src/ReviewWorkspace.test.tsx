import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import ReviewWorkspace from "./ReviewWorkspace";
import { api } from "./api";
import type { Grades } from "./api";

afterEach(() => vi.restoreAllMocks());

const grades: Grades = {
  id: "paper",
  pseudonym: "synthetic-paper",
  status: "REVIEW_REQUIRED",
  revision: 1,
  rubric_version_id: "rubric",
  total: null,
  max_points: "20",
  run_id: "run",
  simulated: true,
  grading_readiness: {
    reason: "ANSWER_TEXT_NOT_READY",
    readable_answers: 0,
    document_id: "original",
    prepared_document_id: null,
    can_prepare: true,
  },
  questions: [
    {
      question_id: "Q1",
      max_points: "20",
      answer_text: "",
      answer_status: "ambiguous",
      source: {
        kind: "pdf",
        document_id: "original",
        page_count: 1,
        references: [],
      },
      state: "NEEDS_REVIEW",
      points: null,
      criteria: [{ id: "c1", points: null, reason: "AMBIGUOUS", evidence: [] }],
      review: { id: "review", revision: 1, reason: "AMBIGUOUS" },
      attempts: [],
    },
  ],
};

it("explains missing grading input and offers answer preparation instead of forcing manual marks", async () => {
  const user = userEvent.setup();
  const prepare = vi.fn();
  const json = vi.spyOn(api, "json");
  const onChange = vi.fn(async () => {});
  render(
    <ReviewWorkspace
      grades={grades}
      busy={false}
      perform={async (task) => task()}
      onChange={onChange}
      onPrepareAnswers={prepare}
    />,
  );
  expect(
    screen.getByRole("heading", { name: "Prepare the answer text first" }),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/These are unresolved placeholders/),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("c1 resolved points")).not.toBeVisible();
  expect(
    screen.getByRole("button", { name: "Approve final grade" }),
  ).toBeDisabled();
  await user.click(
    screen.getByRole("button", { name: "Prepare answers for AI grading" }),
  );
  expect(prepare).toHaveBeenCalledOnce();
  expect(json).not.toHaveBeenCalled();
  expect(onChange).not.toHaveBeenCalled();
});

it("offers original-image grading without requiring answer text when visual grading is enabled", () => {
  render(
    <ReviewWorkspace
      grades={{
        ...grades,
        assignment_id: "assignment",
        visual_grading_enabled: true,
      }}
      busy={false}
      perform={async (task) => task()}
      onChange={async () => {}}
    />,
  );
  expect(
    screen.queryByRole("heading", { name: "Prepare the answer text first" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Grade this question from images" }),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("c1 resolved points")).not.toBeVisible();
  expect(
    screen.getByRole("button", { name: "Approve final grade" }),
  ).toBeDisabled();
});

it("opens an existing prepared copy and retains an explicit optional manual grading path", async () => {
  const user = userEvent.setup();
  const prepare = vi.fn();
  render(
    <ReviewWorkspace
      grades={{
        ...grades,
        grading_readiness: {
          ...grades.grading_readiness!,
          prepared_document_id: "prepared-copy",
        },
      }}
      busy={false}
      perform={async (task) => task()}
      onChange={async () => {}}
      onPrepareAnswers={prepare}
    />,
  );
  await user.click(
    screen.getByRole("button", { name: "Open answers for AI grading" }),
  );
  expect(prepare).toHaveBeenCalledOnce();
  await user.click(screen.getByText("Enter marks manually (optional)"));
  expect(screen.getByLabelText("c1 resolved points")).toBeVisible();
  expect(screen.getByRole("button", { name: "Resolve review" })).toBeDisabled();
});
