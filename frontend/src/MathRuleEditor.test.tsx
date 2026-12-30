import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { api } from "./api";
import type { Detail, Rubric } from "./api";
import RubricEditor from "./RubricEditor";
import MathVerificationReport from "./MathVerificationReport";

const rubric: Rubric = {
  max_points: "4",
  questions: [
    {
      id: "Q1",
      type: "numeric",
      max_points: "2",
      expected: { value: "10" },
      criteria: [
        {
          id: "value",
          description: "Reported value",
          max_points: "2",
          increment: "0.5",
        },
      ],
    },
    {
      id: "Q2",
      type: "math",
      max_points: "2",
      criteria: [
        {
          id: "carried",
          description: "Use earlier value consistently",
          max_points: "2",
          increment: "0.5",
        },
      ],
    },
  ],
};
function detail(): Detail {
  return {
    id: "assignment",
    course_id: "course",
    title: "Maths",
    max_points: "4",
    status: "DRAFT",
    budget_limit_usd: "1",
    math_verification_supported: true,
    rubrics: [
      { id: "version", version_no: 1, revision: 1, state: "DRAFT", rubric },
    ],
    submissions: [],
  };
}

it("saves an explicit value/tolerance/units check in the rubric", async () => {
  const user = userEvent.setup();
  const request = vi.spyOn(api, "json").mockResolvedValue([]);
  render(
    <RubricEditor
      detail={detail()}
      sample={rubric}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  // Details can be opened independently for each criterion.
  await user.click(screen.getAllByText("Local maths check")[0]);
  await user.click(
    screen.getByRole("checkbox", { name: "Q1 value enable maths check" }),
  );
  await user.type(screen.getByLabelText("Q1 value expected value"), "10");
  await user.type(screen.getByLabelText("Q1 value answer label"), "mean");
  await user.clear(screen.getByLabelText("Q1 value absolute tolerance"));
  await user.type(screen.getByLabelText("Q1 value absolute tolerance"), "0.1");
  await user.type(screen.getByLabelText("Q1 value required units"), "m");
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(
      "/rubrics/version",
      "PATCH",
      expect.objectContaining({
        rubric: expect.objectContaining({
          questions: expect.arrayContaining([
            expect.objectContaining({
              id: "Q1",
              criteria: [
                expect.objectContaining({
                  math_check: expect.objectContaining({
                    mode: "value",
                    expected_value: "10",
                    answer_label: "mean",
                    abs_tol: "0.1",
                    units: "m",
                  }),
                }),
              ],
            }),
          ]),
        }),
      }),
    ),
  );
});

it("makes the dependency and follow-through policy explicit when a carried input is selected", async () => {
  const user = userEvent.setup();
  const request = vi.spyOn(api, "json").mockResolvedValue([]);
  render(
    <RubricEditor
      detail={detail()}
      sample={rubric}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  await user.click(screen.getAllByText("Local maths check")[1]);
  await user.click(
    screen.getByRole("checkbox", { name: "Q2 carried enable maths check" }),
  );
  await user.selectOptions(
    screen.getByLabelText("Q2 carried check type"),
    "calculation",
  );
  await user.type(
    screen.getByLabelText("Q2 carried accepted expressions"),
    "3*m",
  );
  await user.click(screen.getByRole("button", { name: "Add approved input" }));
  await user.type(screen.getByLabelText("Q2 carried input 1 name"), "m");
  await user.type(
    screen.getByLabelText("Q2 carried input 1 reference value"),
    "10",
  );
  await user.selectOptions(
    screen.getByLabelText("Q2 carried input 1 source"),
    "Q1",
  );
  await user.click(screen.getAllByText("Maths policy and dependencies")[1]);
  expect(
    screen.getByRole("checkbox", { name: "Q2 follow through" }),
  ).toBeChecked();
  expect(
    screen.getByRole("checkbox", { name: "Q2 depends on Q1" }),
  ).toBeChecked();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(
      "/rubrics/version",
      "PATCH",
      expect.objectContaining({
        rubric: expect.objectContaining({
          questions: expect.arrayContaining([
            expect.objectContaining({
              id: "Q2",
              depends_on: ["Q1"],
              policy: expect.objectContaining({ follow_through: true }),
              criteria: [
                expect.objectContaining({
                  math_check: expect.objectContaining({
                    expressions: ["3*m"],
                    inputs: [
                      expect.objectContaining({
                        name: "m",
                        value: "10",
                        question_id: "Q1",
                      }),
                    ],
                  }),
                }),
              ],
            }),
          ]),
        }),
      }),
    ),
  );
});

it("shows carried evidence and the unchanged original provider proposal", async () => {
  const user = userEvent.setup();
  render(
    <MathVerificationReport
      reports={[
        {
          criterion_id: "result",
          mode: "calculation",
          outcome: "pass",
          observed: "36",
          expected: "36",
          expression: "3*m",
          reason: "Consistent calculation",
          route: "follow_through",
          inputs: [
            {
              name: "m",
              value: "12",
              question_id: "Q1",
              evidence: [
                {
                  file_id: "file",
                  sha256: "a".repeat(64),
                  page: 2,
                  excerpt: "mean = 12",
                },
              ],
            },
          ],
          evidence: [],
        },
      ]}
      original={[
        {
          id: "result",
          points: "1",
          reason: "Initial provider score",
          evidence: [],
        },
      ]}
    />,
  );
  expect(screen.getByText(/pass · follow-through/i)).toBeInTheDocument();
  await user.click(screen.getByText("result: Consistent calculation"));
  expect(screen.getByText("m = 12 · carried from Q1")).toBeInTheDocument();
  expect(screen.getByText("Page 2: mean = 12")).toBeInTheDocument();
  await user.click(
    screen.getByText("Original provider proposal before maths checks"),
  );
  expect(
    screen.getByText("result: 1 · Initial provider score"),
  ).toBeInTheDocument();
});
