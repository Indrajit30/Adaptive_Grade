import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { api } from "./api";
import type { Detail, Rubric, RubricImport } from "./api";
import RubricEditor from "./RubricEditor";

const sample: Rubric = {
  max_points: "4",
  questions: [
    {
      id: "Q1",
      type: "text",
      prompt: "",
      reference_answer: "Method and result",
      max_points: "4",
      criteria: [
        { id: "c1", description: "Method", max_points: "4", increment: "0.5" },
      ],
    },
  ],
};
const document: RubricImport = {
  id: "source",
  sha256: "a".repeat(64),
  extraction: {
    flags: [],
    pages: [
      {
        number: 1,
        width: 100,
        height: 100,
        rotation: 0,
        text: "Q1 (4 marks)\nMethod [4 marks]",
        flags: [],
        lines: [
          { start: 0, end: 12, text: "Q1 (4 marks)", bbox: [0, 0, 1, 0.1] },
        ],
      },
    ],
  },
  proposal: {
    rubric: sample,
    references: [{ question_id: "Q1", page: 1, start: 0, end: 12 }],
    flags: [],
    review_notes: ["Confirm the source."],
  },
};
function detail(approved = false): Detail {
  return {
    id: "assignment",
    course_id: "course",
    title: "Quiz",
    max_points: "4",
    budget_limit_usd: "1",
    status: "DRAFT",
    submissions: [],
    rubrics: [
      {
        id: "old-rubric",
        revision: 1,
        version_no: 1,
        state: approved ? "APPROVED" : "DRAFT",
        rubric: sample,
      },
    ],
  };
}

it("imports into a new draft, resets source acknowledgement after edits and saves provenance", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method) => {
      if (path === "/rubric-imports/source") return document;
      if (method === "POST") return {};
      return [];
    });
  vi.spyOn(api, "uploadRubric").mockResolvedValue(document);
  render(
    <RubricEditor
      detail={detail(true)}
      sample={sample}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  await user.click(
    screen.getByRole("button", { name: /Upload professor’s rubric/ }),
  );
  await user.upload(
    screen.getByLabelText("Rubric PDF or text file"),
    new File(["test"], "scheme.pdf", { type: "application/pdf" }),
  );
  await user.click(
    await screen.findByRole("button", {
      name: "Review and edit rubric",
    }),
  );
  expect(screen.getByLabelText("Rubric version")).toHaveValue("new");
  expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
  expect(
    screen.getByRole("button", { name: "Confirm mark distribution" }),
  ).toBeDisabled();
  const acknowledge = screen.getByRole("checkbox", {
    name: /I checked the original marking scheme/,
  });
  await user.click(acknowledge);
  expect(acknowledge).toBeChecked();
  await user.type(
    screen.getByLabelText("Q1 question text"),
    "Explain the method",
  );
  expect(acknowledge).not.toBeChecked();
  await user.click(acknowledge);
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/assignments/assignment/rubrics",
      "POST",
      expect.objectContaining({
        source: expect.objectContaining({
          document_id: "source",
          reviewed: true,
          sha256: "a".repeat(64),
        }),
        unresolved_flags: [],
      }),
    ),
  );
  expect(json.mock.calls.some(([, method]) => method === "PATCH")).toBe(false);
  expect(screen.getByAltText("Original PDF page 1")).toHaveAttribute(
    "src",
    "/api/v1/rubric-imports/source/pages/1/preview",
  );
});

it("allows a manual rubric when the PDF has no recognized marks, and reopens saved uploads", async () => {
  const user = userEvent.setup();
  const manual = {
    ...document,
    proposal: {
      ...document.proposal,
      rubric: null,
      flags: ["NO_RECOGNIZED_QUESTION_HEADINGS"],
    },
  };
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method) => {
      if (path === "/rubric-imports/source") return manual;
      if (method === "POST") return {};
      return [{ id: "source", page_count: 1 }];
    });
  render(
    <RubricEditor
      detail={detail()}
      sample={sample}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  await user.click(
    screen.getByRole("button", { name: /Upload professor’s rubric/ }),
  );
  await user.selectOptions(
    await screen.findByLabelText("Previously uploaded marking scheme"),
    "source",
  );
  await user.click(
    await screen.findByRole("button", {
      name: "Start a manual draft from this PDF",
    }),
  );
  expect(screen.queryByLabelText("Q1 question text")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Add question" }));
  await user.click(screen.getByRole("button", { name: "Add criterion to Q1" }));
  expect(screen.getByLabelText("Q1 c2 description")).toHaveValue(
    "New criterion",
  );
  await user.click(screen.getByRole("button", { name: "Remove criterion c2" }));
  expect(screen.queryByLabelText("Q1 c2 description")).not.toBeInTheDocument();
  await user.selectOptions(screen.getByLabelText("Q1 answer type"), "numeric");
  await user.type(screen.getByLabelText("Expected numeric value"), "2.18");
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/assignments/assignment/rubrics",
      "POST",
      expect.objectContaining({
        questions: [
          expect.objectContaining({
            type: "numeric",
            expected: { value: "2.18" },
          }),
        ],
        source: expect.objectContaining({
          document_id: "source",
          reviewed: false,
          references: [],
        }),
      }),
    ),
  );
});

it("starts a new assignment empty and loads demo questions only when requested", async () => {
  vi.spyOn(api, "json").mockResolvedValue([]);
  const value = detail();
  value.rubrics = [];
  const user = userEvent.setup();
  render(
    <RubricEditor
      detail={value}
      sample={sample}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  expect(
    screen.queryByRole("button", { name: "Save draft" }),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Write my own rubric/ }));
  await screen.findByRole("heading", {
    name: "Start with your marking scheme",
  });
  expect(screen.queryByLabelText("Q1 question text")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Add question" }));
  expect(screen.getByLabelText("Question 1 ID")).toHaveValue("Q1");
  expect(screen.getByLabelText("Q1 reference answer")).toHaveValue("");
  await user.click(screen.getByText("Additional options"));
  await user.click(
    screen.getByRole("button", { name: "Load synthetic rubric" }),
  );
  expect(screen.getByLabelText("Q1 reference answer")).toHaveValue(
    "Method and result",
  );
});

it("reads pasted professor text into a source-linked draft requiring human confirmation", async () => {
  const textSource = { ...document, source_mime: "text/plain" };
  vi.spyOn(api, "json").mockImplementation(async (path) =>
    path === "/rubric-imports/source" ? textSource : [],
  );
  const upload = vi.spyOn(api, "uploadRubric").mockResolvedValue(textSource);
  const value = detail();
  value.rubrics = [];
  const user = userEvent.setup();
  render(
    <RubricEditor
      detail={value}
      sample={sample}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  await user.click(
    screen.getByRole("button", { name: /Upload professor’s rubric/ }),
  );
  await user.click(screen.getByText("Paste rubric text instead"));
  await user.click(screen.getByLabelText("Professor’s rubric text"));
  await user.paste("Q1 (4 marks)\nMethod [4 marks]");
  await user.click(screen.getByRole("button", { name: "Read marking scheme" }));
  await screen.findByAltText("Text preview page 1");
  expect(upload).toHaveBeenCalledWith(
    "/assignments/assignment/rubric-imports",
    expect.objectContaining({ type: "text/plain" }),
    expect.any(String),
  );
  await user.click(
    screen.getByRole("button", { name: "Review and edit rubric" }),
  );
  expect(
    screen.getByRole("checkbox", {
      name: /I checked the original marking scheme/,
    }),
  ).not.toBeChecked();
  expect(
    screen.getByRole("button", { name: "Confirm mark distribution" }),
  ).toBeDisabled();
});

it("uses the updated reading of a saved upload and shows marks before opening a new draft", async () => {
  const user = userEvent.setup();
  const saved = {
    ...document,
    proposal: {
      ...document.proposal,
      rubric: null,
      flags: ["Q1:CRITERION_TOTAL_MISMATCH"],
    },
    current_proposal: document.proposal,
  };
  const original = structuredClone(saved);
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method) => {
      if (path === "/rubric-imports/source") return saved;
      if (method === "POST") return {};
      return [{ id: "source", page_count: 1 }];
    });
  const value = detail();
  value.rubrics = [];
  render(
    <RubricEditor
      detail={value}
      sample={sample}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  await user.click(
    screen.getByRole("button", { name: /Upload professor’s rubric/ }),
  );
  await user.selectOptions(
    await screen.findByLabelText("Previously uploaded marking scheme"),
    "source",
  );
  const table = await screen.findByRole("table", {
    name: "Suggested mark distribution",
  });
  expect(table).toHaveTextContent("Q1");
  expect(
    screen.getByText(/This assignment is worth 4 marks/),
  ).toBeInTheDocument();
  expect(screen.queryByText(/The totals don’t match/)).not.toBeInTheDocument();
  expect(
    screen.getByText(/Found 1 question totalling 4 marks/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/Updated reading of this saved upload/),
  ).toBeInTheDocument();
  expect(screen.queryByText(/the marks do not add up/)).not.toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: "Review and edit rubric" }),
  );
  expect(screen.getByLabelText("Q1 reference answer")).toHaveValue(
    "Method and result",
  );
  expect(
    screen.getByRole("checkbox", {
      name: /I checked the original marking scheme/,
    }),
  ).not.toBeChecked();
  expect(
    screen.getByRole("button", { name: "Confirm mark distribution" }),
  ).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/assignments/assignment/rubrics",
      "POST",
      expect.objectContaining({
        questions: sample.questions,
        source: expect.objectContaining({
          reviewed: false,
          references: document.proposal.references,
        }),
      }),
    ),
  );
  expect(saved).toEqual(original);
});

it("warns about mismatched assignment marks without confusing them with the spending limit", async () => {
  const user = userEvent.setup();
  vi.spyOn(api, "json").mockResolvedValue([]);
  vi.spyOn(api, "uploadRubric").mockResolvedValue(document);
  const value = detail();
  value.rubrics = [];
  value.max_points = "10.00";
  value.budget_limit_usd = "5.000000";
  render(
    <RubricEditor
      detail={value}
      sample={sample}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  await user.click(
    screen.getByRole("button", { name: /Upload professor’s rubric/ }),
  );
  await user.upload(
    screen.getByLabelText("Rubric PDF or text file"),
    new File(["test"], "scheme.pdf", { type: "application/pdf" }),
  );
  expect(
    await screen.findByText(/This assignment is worth 10 marks/),
  ).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("The totals don’t match");
  expect(screen.queryByText(/5.000000 marks/)).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Review and edit rubric" }),
  ).toBeEnabled();
});
