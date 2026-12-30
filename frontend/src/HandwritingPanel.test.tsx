import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "./api";
import type {
  BoundingBox,
  ConfirmedTranscription,
  PDFDocument,
  TranscriptionRequest,
} from "./api";
import HandwritingPanel from "./HandwritingPanel";
import PDFSource from "./PDFSource";
import PDFSubmission from "./PDFSubmission";

const box: BoundingBox = [0.1, 0.1, 0.6, 0.4];
const document: PDFDocument = {
  transcription_supported: true,
  id: "doc",
  revision: 1,
  state: "MAPPING_REQUIRED",
  sha256: "a".repeat(64),
  rubric_version_id: "rubric",
  mapping_flags: [],
  submission_id: null,
  vision_enabled: false,
  vision_model: "gpt-5.4-mini",
  transcription_request_limit_usd: "1",
  questions: [{ id: "Q1", max_points: "3" }],
  suggested_answers: [{ question_id: "Q1", status: "missing", ranges: [] }],
  extraction: {
    flags: ["NO_EXTRACTABLE_TEXT"],
    pages: [
      {
        number: 1,
        width: 600,
        height: 800,
        rotation: 0,
        text: "",
        flags: ["NO_EXTRACTABLE_TEXT"],
        lines: [],
      },
    ],
  },
};
const region: ConfirmedTranscription = {
  id: "region",
  document_id: "doc",
  question_id: "Q1",
  page: 1,
  bbox: box,
  text: "2.18",
  status: "answered",
  ai_request_id: null,
  reason: "",
};
const job: TranscriptionRequest = {
  id: "job",
  document_id: "doc",
  question_id: "Q1",
  page: 1,
  bbox: box,
  model: "gpt-5.4-mini",
  status: "COMPLETED",
  error_code: null,
  actual_cost_usd: "0.001",
  reserved_cost_usd: "0",
  proposal: {
    text: "2.[unclear]",
    status: "ambiguous",
    uncertainties: [{ quote: "[unclear]", description: "Digit unreadable" }],
    notes: "Check source.",
    flags: ["HUMAN_TRANSCRIPTION_CHECK_REQUIRED"],
  },
};

afterEach(() => vi.unstubAllGlobals());

it("normalizes a dragged region against the displayed original page", () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  const change = vi.fn();
  render(<PDFSource documentId="doc" onRegionChange={change} />);
  const preview = screen.getByAltText("Original PDF page 1").parentElement!;
  vi.spyOn(preview, "getBoundingClientRect").mockReturnValue({
    left: 100,
    top: 50,
    width: 200,
    height: 100,
    right: 300,
    bottom: 150,
    x: 100,
    y: 50,
    toJSON: () => ({}),
  });
  fireEvent.pointerDown(preview, {
    button: 0,
    clientX: 120,
    clientY: 70,
    pointerId: 1,
  });
  fireEvent.pointerMove(preview, { clientX: 260, clientY: 130, pointerId: 1 });
  fireEvent.pointerUp(preview, { clientX: 260, clientY: 130, pointerId: 1 });
  expect(change).toHaveBeenCalledWith([0.1, 0.2, 0.8, 0.8]);
});

it("attaches an offline human transcription to the final PDF mapping by immutable ID", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method) => {
      if (path === "/documents/doc/transcriptions" && method === "POST")
        return region;
      if (path === "/documents/doc/confirm") return { id: "submission" };
      return [];
    });
  vi.spyOn(api, "uploadDocument").mockResolvedValue(document);
  render(
    <PDFSubmission
      assignmentId="assignment"
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
    />,
  );
  await user.upload(
    screen.getByLabelText("Submission file"),
    new File(["%PDF"], "scan.pdf", { type: "application/pdf" }),
  );
  await user.click(screen.getByRole("button", { name: "Upload and extract" }));
  await user.click(await screen.findByText("Check or edit an answer"));
  await user.click(screen.getByRole("button", { name: "Use whole page" }));
  await user.type(screen.getByLabelText("Transcribed answer"), "2.18");
  const save = screen.getByRole("button", {
    name: "Save checked answer",
  });
  expect(save).toBeDisabled();
  await user.click(
    screen.getByRole("checkbox", { name: /I checked this answer against/ }),
  );
  await user.click(save);
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/documents/doc/transcriptions",
      "POST",
      expect.objectContaining({
        reviewed: true,
        text: "2.18",
        status: "answered",
        bbox: [0, 0, 1, 1],
      }),
    ),
  );
  await user.selectOptions(screen.getByLabelText("Page 1 review"), "checked");
  await user.type(screen.getByLabelText("Student label"), "scan-001");
  await user.click(
    screen.getByRole("checkbox", { name: /I checked every page/ }),
  );
  await user.click(
    screen.getByRole("button", {
      name: "Add paper for grading",
    }),
  );
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/documents/doc/confirm",
      "POST",
      expect.objectContaining({
        answers: [
          expect.objectContaining({
            question_id: "Q1",
            status: "answered",
            ranges: [],
            transcription_ids: ["region"],
          }),
        ],
      }),
    ),
  );
});

it("keeps a vision proposal separate, requires correction and a reason before confirmation", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method) => {
      if (path === "/documents/doc/transcription-requests" && method === "POST")
        return job;
      if (path === "/documents/doc/transcriptions" && method === "POST")
        return { ...region, ai_request_id: "job" };
      return [];
    });
  const attached = vi.fn();
  render(
    <HandwritingPanel
      document={{ ...document, vision_enabled: true }}
      page={1}
      questionId="Q1"
      region={box}
      busy={false}
      perform={(task) => task()}
      onQuestionChange={() => {}}
      onRegionChange={() => {}}
      onRestoreRegion={() => {}}
      onAttach={attached}
    />,
  );
  await user.click(screen.getByText("Check or edit an answer"));
  await user.click(screen.getByText("More options"));
  await user.click(screen.getByText("Ask AI to read this answer (paid)"));
  const request = screen.getByRole("button", {
    name: "Read selected answer",
  });
  expect(request).toBeDisabled();
  await user.click(
    screen.getByRole("checkbox", { name: /I authorize paid AI transcription/ }),
  );
  expect(request).toBeDisabled();
  await user.click(
    screen.getByRole("checkbox", { name: /I am authorized to send/ }),
  );
  await user.click(request);
  await screen.findByRole("button", {
    name: "Review this saved reading",
  });
  expect(attached).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Transcribed answer")).toHaveValue("");
  await user.click(
    screen.getByRole("button", { name: "Review this saved reading" }),
  );
  expect(screen.getByLabelText("Answer reading status")).toHaveValue(
    "ambiguous",
  );
  await user.selectOptions(
    screen.getByLabelText("Answer reading status"),
    "answered",
  );
  await user.click(
    screen.getByRole("checkbox", { name: /I checked this answer against/ }),
  );
  expect(
    screen.getByRole("button", { name: "Save checked answer" }),
  ).toBeDisabled();
  await user.clear(screen.getByLabelText("Transcribed answer"));
  await user.type(screen.getByLabelText("Transcribed answer"), "2.18");
  await user.type(
    screen.getByLabelText("What did you check or correct? (required)"),
    "Checked the final digits against the original.",
  );
  expect(
    screen.getByRole("checkbox", { name: /I checked this answer against/ }),
  ).not.toBeChecked();
  await user.click(
    screen.getByRole("checkbox", { name: /I checked this answer against/ }),
  );
  await user.click(screen.getByRole("button", { name: "Save checked answer" }));
  await waitFor(() =>
    expect(attached).toHaveBeenCalledWith(
      expect.objectContaining({ ai_request_id: "job" }),
    ),
  );
});

it("keeps numeric selection controls hidden and provides a whole-page keyboard alternative", async () => {
  vi.spyOn(api, "json").mockResolvedValue([]);
  const select = vi.fn();
  render(
    <HandwritingPanel
      document={document}
      page={1}
      questionId="Q1"
      region={null}
      expanded
      busy={false}
      perform={async (task) => task()}
      onQuestionChange={vi.fn()}
      onRegionChange={select}
      onRestoreRegion={vi.fn()}
      onAttach={vi.fn()}
    />,
  );
  expect(
    screen.getByText("Fine-tune selection (optional)").closest("details"),
  ).not.toHaveAttribute("open");
  expect(screen.getByLabelText("Region left")).not.toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Use whole page" }));
  expect(select).toHaveBeenCalledWith([0, 0, 1, 1]);
  expect(
    screen.getByRole("button", { name: "Save checked answer" }),
  ).toBeDisabled();
});

it("clears the previous answer when switching questions instead of carrying its AI text into a new question", async () => {
  vi.spyOn(api, "json").mockResolvedValue([]);
  const props = {
    document,
    page: 1,
    region: box,
    expanded: true,
    busy: false,
    perform: async (task: () => Promise<void>) => task(),
    onQuestionChange: vi.fn(),
    onRegionChange: vi.fn(),
    onRestoreRegion: vi.fn(),
    onAttach: vi.fn(),
  };
  const { rerender } = render(
    <HandwritingPanel {...props} questionId="Q1" reviewRequest={job} />,
  );
  expect(screen.getByLabelText("Transcribed answer")).toHaveValue(
    "2.[unclear]",
  );
  rerender(
    <HandwritingPanel {...props} questionId="Q2" reviewRequest={null} />,
  );
  expect(screen.getByLabelText("Transcribed answer")).toHaveValue("");
  expect(
    screen.getByRole("checkbox", { name: /I checked this answer against/ }),
  ).not.toBeChecked();
  expect(
    screen.getByRole("button", { name: "Save checked answer" }),
  ).toBeDisabled();
});
