import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import VisualReview from "./VisualReview";
import { api } from "./api";
import type { Grades, QuestionGrade } from "./api";

const question: QuestionGrade = {
  question_id: "Q1",
  max_points: "4",
  answer_text: "[unclear]",
  answer_status: "ambiguous",
  state: "NEEDS_REVIEW",
  points: null,
  source: { kind: "pdf", document_id: "doc", page_count: 2, references: [] },
  grading_strategy: "ocr_assisted_visual",
  criteria: [
    {
      id: "method",
      description: "(a) Correct method",
      maximum_marks: "2",
      points: "2",
      reason: "Visible correct method",
      evidence: [],
      assessment: {
        subquestion_id: "Q1.a",
        observed_status: "answered",
        observed_answer: "4/sqrt(16)",
        observed_working: [],
        alternative_readings: [],
        inferred_interpretation: null,
        expected_answer: null,
        recognition: "resolved",
        structure: "resolved",
        grading: "resolved",
        requires_review: false,
        flags: [],
      },
    },
    {
      id: "result",
      description: "(b) Final result",
      maximum_marks: "2",
      points: null,
      reason: "The digit is unclear",
      evidence: [
        {
          file_id: "file",
          sha256: "a".repeat(64),
          page: 1,
          source_image_id: "crop",
        },
      ],
      assessment: {
        subquestion_id: "Q1.b",
        observed_status: "ambiguous",
        observed_answer: "2.?8",
        observed_working: [],
        alternative_readings: ["2.18", "2.78"],
        inferred_interpretation: null,
        expected_answer: null,
        recognition: "uncertain",
        structure: "resolved",
        grading: "not_assessed",
        requires_review: true,
        flags: [],
      },
    },
  ],
  review: { id: "review", revision: 1, reason: "Recognition uncertain" },
  attempts: [],
};
const grades = {
  id: "paper",
  assignment_id: "assignment",
  pseudonym: "Synthetic",
  status: "REVIEW_REQUIRED",
  revision: 3,
  rubric_version_id: "rubric",
  run_id: "old",
  max_points: "4",
  total: null,
  simulated: false,
  questions: [question],
} as Grades;
const perform = async (task: () => Promise<void>) => task();
afterEach(() => vi.restoreAllMocks());

it("explains an image-context stop without calling the handwriting unreadable", () => {
  render(
    <VisualReview
      grades={grades}
      question={{
        ...question,
        criteria: question.criteria.map((c) => ({
          ...c,
          points: null,
          reason: "VISUAL_CONTEXT_LIMIT",
          evaluation_status: "unprocessed",
        })),
      }}
      busy={false}
      perform={async (task) => task()}
      onChange={async () => {}}
    />,
  );
  expect(
    screen.getByText("Grading stopped before reading this question"),
  ).toBeInTheDocument();
  expect(screen.queryByText("VISUAL_CONTEXT_LIMIT")).not.toBeInTheDocument();
  expect(screen.queryByText("Check what was written.")).not.toBeInTheDocument();
  expect(screen.queryByText("Not reliably read")).not.toBeInTheDocument();
  expect(document.querySelectorAll(".visual-criterion")).toHaveLength(0);
});

it("asks for the ambiguous reading and sends only a targeted source correction, not marks", async () => {
  const user = userEvent.setup();
  const json = vi.spyOn(api, "json").mockResolvedValue({
    run: { id: "new", status: "QUEUED" },
    status: "REGRADING",
  });
  render(
    <VisualReview
      grades={grades}
      question={question}
      busy={false}
      perform={perform}
      onChange={async () => {}}
    />,
  );
  expect(screen.getByText("2 / 2")).toBeInTheDocument();
  await user.selectOptions(screen.getByLabelText("Question part"), "result");
  await user.click(screen.getByRole("button", { name: "2.78" }));
  expect(screen.getByLabelText("What did the student write?")).toHaveValue(
    "2.78",
  );
  expect(
    screen.getByRole("button", { name: "Save correction and regrade" }),
  ).toBeDisabled();
  await user.click(
    screen.getByRole("checkbox", { name: /Use AI for this review/ }),
  );
  await user.click(
    screen.getByRole("button", { name: "Save correction and regrade" }),
  );
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/submissions/paper/source-corrections",
      "POST",
      expect.objectContaining({
        criterion_ids: ["result"],
        text: "2.78",
        kind: "recognition",
      }),
    ),
  );
  const body = json.mock.calls.find(([path]) =>
    path.includes("source-corrections"),
  )?.[2];
  expect(body).not.toHaveProperty("points");
});

it("can mark a reading unreadable without inventing an answer or assigning zero", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockResolvedValue({ run: null, status: "SAVED" });
  render(
    <VisualReview
      grades={grades}
      question={question}
      busy={false}
      perform={perform}
      onChange={async () => {}}
    />,
  );
  await user.selectOptions(screen.getByLabelText("Question part"), "result");
  await user.click(
    screen.getByRole("checkbox", { name: "I cannot read this answer" }),
  );
  await user.click(
    screen.getByRole("checkbox", { name: /Use AI for this review/ }),
  );
  await user.click(
    screen.getByRole("button", { name: "Save correction and regrade" }),
  );
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/submissions/paper/source-corrections",
      "POST",
      expect.objectContaining({ text: "", observed_status: "illegible" }),
    ),
  );
});

it("supports source reassociation using question parts and pages without coordinate inputs", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockResolvedValue({ run: null, status: "SAVED" });
  render(
    <VisualReview
      grades={grades}
      question={question}
      busy={false}
      perform={perform}
      onChange={async () => {}}
    />,
  );
  await user.selectOptions(screen.getByLabelText("Question part"), "result");
  await user.selectOptions(
    screen.getByLabelText("What needs correcting?"),
    "structure",
  );
  await user.selectOptions(
    screen.getByLabelText("This work belongs to"),
    "Q1|method",
  );
  await user.selectOptions(screen.getByLabelText("Original answer page"), "2");
  await user.click(
    screen.getByRole("checkbox", { name: /Use AI for this review/ }),
  );
  await user.click(
    screen.getByRole("button", { name: "Save correction and regrade" }),
  );
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/submissions/paper/source-corrections",
      "POST",
      expect.objectContaining({
        criterion_ids: ["method"],
        source_criterion_ids: ["result"],
        regions: [{ page: 2, bbox: [0, 0, 1, 1] }],
      }),
    ),
  );
  expect(screen.queryByLabelText(/coordinates/i)).not.toBeInTheDocument();
});

it("offers visual grading of legacy unresolved answers without requiring transcription", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockResolvedValue({ id: "run", status: "QUEUED" });
  render(
    <VisualReview
      grades={grades}
      question={{ ...question, grading_strategy: "text_only" }}
      busy={false}
      perform={perform}
      onChange={async () => {}}
    />,
  );
  await user.click(
    screen.getByRole("checkbox", { name: /Use AI for this review/ }),
  );
  await user.click(
    screen.getByRole("button", { name: "Grade this question from images" }),
  );
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/assignments/assignment/runs",
      "POST",
      expect.objectContaining({
        grading_strategy: "ocr_assisted_visual",
        execution_mode: "visual_background",
        question_ids: ["Q1"],
      }),
    ),
  );
});
