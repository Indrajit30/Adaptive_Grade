import { useState } from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "./api";
import type { Grades } from "./api";
import SimpleResults from "./SimpleResults";

afterEach(() => vi.restoreAllMocks());

function example(): Grades {
  return {
    id: "paper",
    pseudonym: "Paper 1",
    status: "REVIEW_REQUIRED",
    total: null,
    max_points: "7",
    provisional_points: "4",
    unresolved_maximum: "3",
    cost: { known_cost_usd: "0.47", held_cost_usd: "0" },
    questions: [
      {
        question_id: "Q4",
        points: null,
        max_points: "5",
        resolved_points: "2",
        unresolved_maximum: "3",
        source: {
          document_id: "document",
          page_count: 8,
          references: [{ page: 6, bbox: null }],
        },
        approved_context: {
          prompt: "Calculate the interval",
          reference_answer: "The interval includes zero.",
          criteria: [
            {
              id: "c1",
              description: "Working",
              max_points: "2",
              increment: "1",
            },
            {
              id: "c5",
              description: "Interval",
              max_points: "3",
              increment: "1",
            },
          ],
        },
        criteria: [
          { id: "c1", points: "2", reason: "Correct working.", evidence: [] },
          {
            id: "c5",
            points: null,
            maximum_marks: "3",
            description: "Interval",
            reason: "Check the endpoint.",
            evidence: [{ page: 7 }],
            assessment: {
              requires_review: true,
              subquestion_id: "Q4.e",
              alternative_readings: [
                "The last digit could be 1 or 7.",
                "Part of the interpretation sentence is obscured.",
              ],
              inferred_interpretation:
                "The interval may include zero depending on the last digit.",
              flags: ["MULTIPLE_PLAUSIBLE_READINGS"],
            },
          },
        ],
        review: { id: "review4", revision: 2, reason: "UNRESOLVED_CRITERION" },
      },
      {
        question_id: "Q5",
        points: "2",
        max_points: "2",
        answer_text: "Student's written answer",
        criteria: [
          {
            id: "c6",
            points: "2",
            maximum_marks: "2",
            description: "Hypotheses",
            reason: "Correct hypotheses.",
            evidence: [],
            assessment: {
              requires_review: true,
              flags: ["IMAGE_OCR_CONTRADICTION"],
            },
          },
        ],
        review: { id: "review5", revision: 1, reason: "UNRESOLVED_CRITERION" },
      },
    ],
  } as unknown as Grades;
}

function Harness({ readOnly = false }: { readOnly?: boolean }) {
  const [grades, setGrades] = useState(example);
  return (
    <SimpleResults grades={grades} onChange={setGrades} readOnly={readOnly} />
  );
}

it("opens the flagged part at its evidence page, switches questions and closes without writes", async () => {
  const request = vi.spyOn(api, "json");
  const user = userEvent.setup();
  render(<Harness />);
  expect(
    screen.queryByRole("region", { name: "Recheck Q4" }),
  ).not.toBeInTheDocument();
  expect(screen.getByText(/Q4.e.*require rechecking/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "View breakdown Q4" }));
  await user.click(screen.getByRole("button", { name: "Recheck Q4.e" }));
  expect(screen.getByRole("heading", { name: "Recheck Q4" })).toHaveFocus();
  expect(
    screen.getByRole("img", { name: "Original PDF page 7" }),
  ).toHaveAttribute("src", "/api/v1/documents/document/pages/7/preview");
  expect(screen.getByText(/more than one possible reading/)).toBeVisible();
  const panel = within(screen.getByRole("region", { name: "Recheck Q4" }));
  expect(panel.getByText("The last digit could be 1 or 7.")).toBeVisible();
  expect(
    panel.getByText("Part of the interpretation sentence is obscured."),
  ).toBeVisible();
  expect(
    panel.getByText(
      /The interval may include zero depending on the last digit/,
    ),
  ).toBeVisible();
  expect(screen.getByRole("spinbutton", { name: "Q4 c5 marks" })).toHaveValue(
    null,
  );
  expect(screen.getAllByText("Correct working.")[0]).toBeVisible();
  await user.click(
    within(screen.getByRole("region", { name: "Recheck Q4" })).getByText(
      "Marking scheme",
      { selector: "summary" },
    ),
  );
  expect(panel.getByText("The interval includes zero.")).toBeVisible();
  expect(
    screen.queryByText("MULTIPLE_PLAUSIBLE_READINGS"),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "View breakdown Q5" }));
  await user.click(screen.getByRole("button", { name: "Recheck Q5" }));
  expect(
    within(screen.getByRole("region", { name: "Recheck Q5" })).getByText(
      /image reading and saved transcription disagree/,
    ),
  ).toBeVisible();
  expect(
    within(screen.getByRole("region", { name: "Recheck Q5" })).getByText(
      /did not save the conflicting text/,
    ),
  ).toBeVisible();
  expect(screen.getAllByText("Student's written answer")[0]).toBeVisible();
  expect(
    screen.queryByRole("heading", { name: "Recheck Q4" }),
  ).not.toBeInTheDocument();
  await user.click(
    within(screen.getByRole("region", { name: "Recheck Q5" })).getByRole(
      "button",
      { name: "Close" },
    ),
  );
  expect(
    screen.queryByRole("region", { name: "Recheck Q5" }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Recheck Q5" })).toHaveFocus();
  expect(request).not.toHaveBeenCalled();
});

it("saves missing marks with the review revision, preserves other marks and refreshes totals without AI cost", async () => {
  const updated = example();
  updated.provisional_points = "7";
  updated.unresolved_maximum = "0";
  updated.total = "7";
  updated.questions[0] = {
    ...updated.questions[0],
    points: "5",
    review: null,
    criteria: updated.questions[0].criteria.map((c) => ({
      ...c,
      points: c.id === "c5" ? "3" : c.points,
      assessment: c.assessment
        ? { ...c.assessment, requires_review: false }
        : null,
    })),
  };
  const request = vi.spyOn(api, "json").mockResolvedValue(updated);
  const user = userEvent.setup();
  render(<Harness />);
  await user.click(screen.getByRole("button", { name: "View breakdown Q4" }));
  await user.click(screen.getByRole("button", { name: "Recheck Q4.e" }));
  const save = screen.getByRole("button", { name: "Save checked marks" });
  expect(save).toBeDisabled();
  await user.type(
    screen.getByLabelText("What did you check or change?"),
    "Checked the interval against the original.",
  );
  expect(save).toBeDisabled();
  const marks = screen.getByRole("spinbutton", { name: "Q4 c5 marks" });
  await user.type(marks, "4");
  await user.click(save);
  expect(request).not.toHaveBeenCalled();
  await user.clear(marks);
  await user.type(marks, "3");
  await user.click(save);
  await waitFor(() => expect(screen.getByText("7 / 7")).toBeInTheDocument());
  expect(request).toHaveBeenCalledExactlyOnceWith(
    "/reviews/review4/resolve",
    "POST",
    {
      expected_revision: 2,
      reason: "Checked the interval against the original.",
      criteria: [
        { id: "c1", points: "2" },
        { id: "c5", points: "3" },
      ],
    },
  );
  expect(
    screen.queryByRole("button", { name: "Recheck Q4" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "View breakdown Q5" }),
  ).toBeEnabled();
  expect(screen.queryByText(/US\$/)).not.toBeInTheDocument();
  expect(
    screen.getByText(/Recheck saved. The marks and total have been updated/),
  ).toBeInTheDocument();
});

it("allows confirming existing marks and keeps edits when saving fails", async () => {
  const request = vi
    .spyOn(api, "json")
    .mockRejectedValue(new Error("The review changed. Reload the results."));
  const user = userEvent.setup();
  render(<Harness />);
  await user.click(screen.getByRole("button", { name: "View breakdown Q5" }));
  await user.click(screen.getByRole("button", { name: "Recheck Q5" }));
  await user.type(
    screen.getByLabelText("What did you check or change?"),
    "Confirmed against the original answer.",
  );
  await user.click(screen.getByRole("button", { name: "Save checked marks" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The review changed.",
  );
  expect(screen.getByRole("spinbutton", { name: "Q5 c6 marks" })).toHaveValue(
    2,
  );
  expect(
    screen.getByRole("button", { name: "Save checked marks" }),
  ).toBeEnabled();
  expect(request).toHaveBeenCalledExactlyOnceWith(
    "/reviews/review5/resolve",
    "POST",
    {
      expected_revision: 1,
      reason: "Confirmed against the original answer.",
      criteria: [{ id: "c6", points: "2" }],
    },
  );
  expect(screen.queryByText(/US\$/)).not.toBeInTheDocument();
});

it("keeps recovery results read-only and clears the open panel when switching papers", async () => {
  const user = userEvent.setup();
  const request = vi.spyOn(api, "json");
  const { rerender } = render(
    <SimpleResults grades={example()} readOnly onChange={vi.fn()} />,
  );
  await user.click(screen.getByRole("button", { name: "View breakdown Q5" }));
  await user.click(screen.getByRole("button", { name: "Recheck Q5" }));
  expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Save checked marks" }),
  ).not.toBeInTheDocument();
  rerender(
    <SimpleResults grades={{ ...example(), id: "other-paper" }} readOnly />,
  );
  expect(
    screen.queryByRole("region", { name: "Recheck Q5" }),
  ).not.toBeInTheDocument();
  expect(request).not.toHaveBeenCalled();
});
