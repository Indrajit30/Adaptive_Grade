import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { api } from "./api";
import type { Rubric, RubricAIRequest, RubricImport } from "./api";
import RubricAIControls from "./RubricAIControls";
import RubricEditor from "./RubricEditor";

const rubric: Rubric = {
  max_points: "4",
  questions: [
    {
      id: "Q1",
      type: "math",
      prompt: "Find SE",
      reference_answer: "SE=1",
      max_points: "4",
      criteria: [
        {
          id: "method",
          description: "Method",
          max_points: "4",
          increment: "0.5",
        },
      ],
    },
  ],
  unresolved_flags: ["SOURCE_REVIEW_REQUIRED", "AI_GAP:G1"],
};
const doc: RubricImport = {
  id: "source",
  sha256: "a".repeat(64),
  ai_enabled: true,
  ai_model: "gpt-6.2-sol",
  ai_request_limit_usd: "1",
  extraction: { pages: [], flags: [] },
  proposal: { rubric: null, references: [], flags: [], review_notes: [] },
};
const job: RubricAIRequest = {
  id: "ai-request",
  import_id: "source",
  model: "gpt-6.2-sol",
  status: "COMPLETED",
  error_code: null,
  actual_cost_usd: "0.001",
  reserved_cost_usd: "0",
  unreconciled_calls: 0,
  proposal: {
    draft: rubric,
    references: [],
    citations: [
      {
        question_id: "Q1",
        criterion_id: "method",
        page: 1,
        start: 0,
        end: 6,
        quote: "Method",
      },
    ],
    gaps: [
      {
        id: "G1",
        question_id: "Q1",
        description: "Confirm the permitted increment.",
      },
    ],
    pages: [{ source_id: "p1", disposition: "used" }],
    review_notes: [],
  },
};

it("requires both acknowledgements and reuses the same request key when retrieving", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (_path, method) =>
      method === "POST" ? job : [],
    );
  const onDraft = vi.fn();
  render(
    <RubricAIControls
      document={doc}
      assignmentCap="1"
      busy={false}
      perform={(task) => task()}
      onDraft={onDraft}
      onSelect={() => {}}
    />,
  );
  const generate = screen.getByRole("button", {
    name: "Generate AI draft (paid)",
  });
  expect(generate).toBeDisabled();
  await user.click(
    screen.getByRole("checkbox", { name: /I authorize paid AI reading/ }),
  );
  expect(generate).toBeDisabled();
  await user.click(
    screen.getByRole("checkbox", { name: /I am authorized to send/ }),
  );
  await user.click(generate);
  await user.click(
    await screen.findByRole("button", {
      name: "Retrieve this request (no new call)",
    }),
  );
  const calls = json.mock.calls.filter(([, method]) => method === "POST");
  expect(calls).toHaveLength(2);
  expect(calls[0][2]).toEqual(calls[1][2]);
  expect(calls[0][2]).toEqual(
    expect.objectContaining({
      allow_live: true,
      content_authorized: true,
      spend_cap_usd: "0.1",
    }),
  );
  await user.click(
    screen.getByRole("button", { name: "Use AI proposal in a new draft" }),
  );
  expect(onDraft).toHaveBeenCalledWith(
    expect.objectContaining({
      source: expect.objectContaining({
        ai_request_id: "ai-request",
        reviewed: false,
        gap_resolutions: {},
      }),
    }),
  );
  await user.click(
    screen.getByRole("button", { name: "Prepare a new paid request" }),
  );
  expect(
    screen.getByRole("button", { name: "Generate AI draft (paid)" }),
  ).toBeDisabled();
});

it("keeps paid drafting disabled while saved proposals remain usable", async () => {
  const user = userEvent.setup();
  const json = vi.spyOn(api, "json").mockResolvedValue([job]);
  const onDraft = vi.fn();
  render(
    <RubricAIControls
      document={{ ...doc, ai_enabled: false }}
      assignmentCap="1"
      busy={false}
      perform={(task) => task()}
      onDraft={onDraft}
      onSelect={() => {}}
    />,
  );
  expect(
    screen.getByRole("button", { name: "Generate AI draft (paid)" }),
  ).toBeDisabled();
  await user.selectOptions(
    await screen.findByLabelText("Saved AI requests"),
    "ai-request",
  );
  await user.click(
    screen.getByRole("button", { name: "Use AI proposal in a new draft" }),
  );
  expect(onDraft).toHaveBeenCalledOnce();
  expect(json.mock.calls.every(([, method]) => method !== "POST")).toBe(true);
});

it("records AI gap resolutions and resets source review before saving a draft", async () => {
  const user = userEvent.setup();
  const imported = structuredClone(rubric);
  imported.source = {
    document_id: "source",
    sha256: "a".repeat(64),
    ai_request_id: "ai-request",
    reviewed: true,
    references: [],
    gap_resolutions: {},
  };
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method) => {
      if (path === "/rubric-ai-drafts/ai-request") return job;
      if (path === "/rubric-imports/source") return doc;
      if (method === "PATCH") return {};
      return [];
    });
  render(
    <RubricEditor
      detail={{
        id: "assignment",
        course_id: "course",
        title: "Quiz",
        max_points: "4",
        budget_limit_usd: "1",
        status: "DRAFT",
        submissions: [],
        rubrics: [
          {
            id: "version",
            version_no: 1,
            revision: 1,
            state: "DRAFT",
            rubric: imported,
          },
        ],
      }}
      sample={rubric}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  expect(
    screen.getByRole("button", { name: "Confirm mark distribution" }),
  ).toBeDisabled();
  await user.type(
    await screen.findByLabelText("Resolution for G1"),
    "Confirmed half-point increments.",
  );
  const acknowledgement = screen.getByRole("checkbox", {
    name: /I checked the original marking scheme/,
  });
  expect(acknowledgement).not.toBeChecked();
  await user.click(acknowledgement);
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/rubrics/version",
      "PATCH",
      expect.objectContaining({
        rubric: expect.objectContaining({
          unresolved_flags: [],
          source: expect.objectContaining({
            reviewed: true,
            gap_resolutions: { G1: "Confirmed half-point increments." },
          }),
        }),
      }),
    ),
  );
});
