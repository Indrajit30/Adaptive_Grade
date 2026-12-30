import { useCallback, useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import PDFSubmission from "./PDFSubmission";
import { DOCX_MIME } from "./api";
import type { PDFDocument } from "./api";

afterEach(() => vi.unstubAllGlobals());

function mockServer({
  unicode = false,
  unreadable = false,
  mime = "application/pdf",
} = {}) {
  const document: PDFDocument = {
    transcription_supported: mime !== DOCX_MIME,
    vision_enabled: false,
    source_mime: mime,
    id: "doc",
    revision: 1,
    state: "MAPPING_REQUIRED",
    sha256: "a".repeat(64),
    rubric_version_id: "rubric",
    mapping_flags: [],
    submission_id: null,
    questions: [{ id: "Q1", max_points: "2" }],
    suggested_answers: [
      {
        question_id: "Q1",
        status: unreadable ? "ambiguous" : "answered",
        ranges: unreadable ? [] : [{ page: 1, start: 4, end: 5 }],
      },
    ],
    extraction: {
      flags: unreadable ? ["NO_EXTRACTABLE_TEXT", "IMAGE_CONTENT_PRESENT"] : [],
      pages: [
        {
          number: 1,
          width: 600,
          height: 800,
          rotation: 0,
          text: unreadable ? "" : unicode ? "𝑥 Q1: B\n" : "Q1: B\n",
          flags: unreadable
            ? ["NO_EXTRACTABLE_TEXT", "IMAGE_CONTENT_PRESENT"]
            : [],
          lines: [],
        },
        {
          number: 2,
          width: 600,
          height: 800,
          rotation: 0,
          text: "Reference material\n",
          flags: [],
          lines: [],
        },
      ],
    },
  };
  let confirmedBody: Record<string, unknown> | null = null;
  let layoutBody: {
    pages: { document_id: string; page: number; rotation: number }[];
  } | null = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      const response = (value: unknown) =>
        new Response(JSON.stringify(value), { status: 200 });
      if (path === "/api/v1/assignments/assignment/prepared-documents") {
        layoutBody = JSON.parse(String(init?.body));
        return response({
          ...document,
          id: "prepared",
          preparation: {
            pages: layoutBody!.pages.map((p) => ({
              ...p,
              file_id: "original-file",
              sha256: document.sha256,
              mime,
            })),
          },
        });
      }
      if (path === "/api/v1/assignments/assignment/documents") {
        if (init?.method === "POST") {
          expect((init.headers as Record<string, string>)["Content-Type"]).toBe(
            mime,
          );
          expect(
            (init.headers as Record<string, string>)["Idempotency-Key"],
          ).toBeTruthy();
          return response(document);
        }
        return response([]);
      }
      if (
        path === "/api/v1/documents/doc/transcriptions" ||
        path === "/api/v1/documents/doc/transcription-requests"
      )
        return response([]);
      if (path === "/api/v1/documents/doc") return response(document);
      if (path === "/api/v1/documents/older")
        return response({
          ...document,
          id: "older",
          identical_read_upload: null,
          reading_suggestions: [savedReading("older")],
        });
      if (
        path === "/api/v1/documents/older/transcriptions" ||
        path === "/api/v1/documents/older/transcription-requests"
      )
        return response([]);
      if (path === "/api/v1/documents/doc/confirm") {
        confirmedBody = JSON.parse(String(init?.body));
        return response({ id: "submission" });
      }
      throw new Error(`Unexpected route ${path}`);
    }),
  );
  return { body: () => confirmedBody, layout: () => layoutBody, document };
}

function Harness({ refresh }: { refresh: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const perform = useCallback(async (task: () => Promise<void>) => {
    setBusy(true);
    try {
      await task();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }, []);
  return (
    <>
      {error && <p role="alert">{error}</p>}
      <PDFSubmission
        assignmentId="assignment"
        busy={busy}
        perform={perform}
        refresh={refresh}
      />
    </>
  );
}

async function upload(user: ReturnType<typeof userEvent.setup>) {
  await waitFor(() =>
    expect(screen.getByLabelText("Submission file")).toBeEnabled(),
  );
  await user.upload(
    screen.getByLabelText("Submission file"),
    new File(["%PDF-synthetic"], "sample.pdf", { type: "application/pdf" }),
  );
  await user.click(screen.getByRole("button", { name: "Upload and extract" }));
  await screen.findByRole("heading", { name: "Answers to review" });
}

async function confirmPages(user: ReturnType<typeof userEvent.setup>) {
  await user.selectOptions(screen.getByLabelText("Page 1 review"), "checked");
  await user.selectOptions(screen.getByLabelText("Original page"), "2");
  await user.selectOptions(screen.getByLabelText("Page 2 review"), "checked");
  await user.type(screen.getByLabelText("Student label"), "pdf-001");
  await user.click(
    screen.getByRole("checkbox", { name: /I checked every page/ }),
  );
}

it("requires a page decision and mapping acknowledgement before adding a PDF submission", async () => {
  const server = mockServer();
  const user = userEvent.setup();
  const refresh = vi.fn(async () => {});
  render(<Harness refresh={refresh} />);
  await upload(user);
  const confirm = screen.getByRole("button", {
    name: "Add paper for grading",
  });
  expect(confirm).toBeDisabled();
  expect(confirm).toHaveAccessibleDescription(/Enter a student label/);
  expect(screen.getByText("Page reviews: 0 of 2 recorded")).toBeInTheDocument();
  await user.type(screen.getByLabelText("Student label"), "pdf-001");
  expect(
    screen.queryByText("Enter a student label below."),
  ).not.toBeInTheDocument();
  await user.selectOptions(screen.getByLabelText("Page 1 review"), "checked");
  expect(
    screen.getByText("Record a review for 1 remaining page."),
  ).toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: "Review page 2: not reviewed" }),
  );
  expect(screen.getByLabelText("Original page")).toHaveValue("2");
  expect(screen.getByText("Page reviews: 1 of 2 recorded")).toBeInTheDocument();
  expect(server.body()).toBeNull();
  await user.selectOptions(screen.getByLabelText("Page 2 review"), "checked");
  expect(confirm).toBeDisabled();
  expect(confirm).toHaveAccessibleDescription(/Tick the final confirmation/);
  await user.click(
    screen.getByRole("checkbox", { name: /I checked every page/ }),
  );
  expect(screen.getByText("Ready to add this paper")).toBeInTheDocument();
  expect(confirm).toBeEnabled();
  await user.click(confirm);
  await screen.findByText(/Paper added/);
  expect(server.body()).toMatchObject({
    confirmed: true,
    pseudonym: "pdf-001",
    page_reviews: [
      { page: 1, status: "checked" },
      { page: 2, status: "checked" },
    ],
  });
  expect(refresh).toHaveBeenCalledOnce();
});

it("converts text selections to Unicode code-point offsets for server mapping", async () => {
  const server = mockServer({ unicode: true });
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  const area = screen.getByRole("textbox", {
    name: "Extracted page text",
  }) as HTMLTextAreaElement;
  await user.click(area);
  const start = area.value.indexOf("B");
  area.setSelectionRange(start, start + 1);
  fireEvent.select(area);
  await user.click(screen.getByRole("button", { name: "Replace mapping" }));
  await confirmPages(user);
  await user.click(
    screen.getByRole("button", {
      name: "Add paper for grading",
    }),
  );
  await screen.findByText(/Paper added/);
  expect(server.body()).toMatchObject({
    answers: [
      {
        question_id: "Q1",
        status: "answered",
        ranges: [{ page: 1, start: 6, end: 7 }],
      },
    ],
  });
});

it("keeps image-only pages explicit and lets the instructor mark an answer illegible", async () => {
  const server = mockServer({ unreadable: true });
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  expect(
    screen.getByText(/Unread answers are not missing answers/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/Automatic handwriting reading is currently off/),
  ).toBeInTheDocument();
  expect(
    screen.getByText("Check or edit an answer").closest("details"),
  ).not.toHaveAttribute("open");
  expect(screen.getByText("Q1 has not been read")).toBeInTheDocument();
  expect(screen.getByLabelText("Q1 document answer status")).toHaveValue(
    "ambiguous",
  );
  await user.selectOptions(
    screen.getByLabelText("Q1 document answer status"),
    "illegible",
  );
  await confirmPages(user);
  await user.click(
    screen.getByRole("button", {
      name: "Add paper for grading",
    }),
  );
  await screen.findByText(/Paper added/);
  expect(server.body()).toMatchObject({
    answers: [
      {
        question_id: "Q1",
        status: "illegible",
        ranges: [{ page: 1, start: 0, end: 0 }],
      },
    ],
  });
});

it("opens a batch document with its pseudonym and retains human confirmation", async () => {
  const server = mockServer();
  render(
    <PDFSubmission
      assignmentId="assignment"
      initialDocumentId="doc"
      initialPseudonym="batch-student"
      busy={false}
      perform={async (task) => {
        await task();
      }}
      refresh={async () => {}}
    />,
  );
  await screen.findByRole("heading", { name: "Answers to review" });
  expect(screen.getByLabelText("Student label")).toHaveValue("batch-student");
  expect(
    screen.getByRole("button", {
      name: "Add paper for grading",
    }),
  ).toBeDisabled();
  expect(server.body()).toBeNull();
});

it.each([
  ["image/png", "answer.png"],
  ["image/jpeg", "answer.jpg"],
])(
  "uploads %s with its MIME and keeps page confirmation required",
  async (mime, filename) => {
    mockServer({ unreadable: true, mime });
    const user = userEvent.setup();
    render(<Harness refresh={async () => {}} />);
    await waitFor(() =>
      expect(screen.getByLabelText("Submission file")).toBeEnabled(),
    );
    await user.upload(
      screen.getByLabelText("Submission file"),
      new File(["synthetic-image"], filename, { type: mime }),
    );
    await user.click(
      screen.getByRole("button", { name: "Upload and extract" }),
    );
    await screen.findByRole("heading", { name: "Answers to review" });
    expect(screen.getByAltText("Original image page 1")).toHaveAttribute(
      "src",
      "/api/v1/documents/doc/pages/1/preview",
    );
    expect(
      screen.getByRole("link", { name: "Download original image" }),
    ).toHaveAttribute("href", "/api/v1/documents/doc/source");
    expect(
      screen.getByRole("button", {
        name: "Add paper for grading",
      }),
    ).toBeDisabled();
  },
);

it("applies page order and rotation as a new copy and requires fresh page checks", async () => {
  const server = mockServer();
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  await user.selectOptions(screen.getByLabelText("Page 1 review"), "checked");
  await user.click(screen.getByText("Rotate or reorder pages (optional)"));
  await user.selectOptions(screen.getByLabelText("Page 1 rotation"), "90");
  await user.click(screen.getByRole("button", { name: "Move page 2 up" }));
  await user.click(
    screen.getByRole("button", {
      name: "Apply layout and start fresh mapping",
    }),
  );
  await screen.findByAltText("Prepared PDF page 1");
  expect(server.layout()?.pages).toEqual([
    { document_id: "doc", page: 2, rotation: 0 },
    { document_id: "doc", page: 1, rotation: 90 },
  ]);
  expect(screen.getByLabelText("Page 1 review")).toHaveValue("");
  expect(
    screen.getByRole("button", { name: "Add paper for grading" }),
  ).toBeDisabled();
  await user.click(
    screen.getByRole("checkbox", { name: "Compare unchanged original" }),
  );
  expect(screen.getByAltText("Original PDF page 2")).toHaveAttribute(
    "src",
    "/api/v1/documents/doc/pages/2/preview",
  );
  expect(
    screen.getByRole("link", { name: "Download prepared PDF" }),
  ).toHaveAttribute("href", "/api/v1/documents/prepared/source");
});

it("combines multiple photo uploads only after arranging them and resumes a partial upload", async () => {
  const attempts: { key: string; mime: string }[] = [];
  let firstKey = "";
  let failedOnce = false;
  let layout: unknown = null;
  const photo = (id: string): PDFDocument => ({
    id,
    source_mime: "image/png",
    revision: 1,
    state: "MAPPING_REQUIRED",
    sha256: "a".repeat(64),
    rubric_version_id: "rubric",
    questions: [{ id: "Q1", max_points: "2" }],
    suggested_answers: [{ question_id: "Q1", status: "missing", ranges: [] }],
    mapping_flags: [],
    submission_id: null,
    extraction: {
      flags: ["NO_EXTRACTABLE_TEXT"],
      pages: [
        {
          number: 1,
          width: 300,
          height: 200,
          text: "",
          rotation: 0,
          lines: [],
          flags: [],
        },
      ],
    },
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const response = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), { status });
      if (String(input).endsWith("/prepared-documents")) {
        layout = JSON.parse(String(init?.body));
        const value = photo("prepared");
        value.source_mime = "application/pdf";
        value.extraction.pages.push({
          ...value.extraction.pages[0],
          number: 2,
        });
        return response(value);
      }
      if (init?.method !== "POST") return response([]);
      const headers = init.headers as Record<string, string>;
      const token = headers["Idempotency-Key"];
      attempts.push({ key: token, mime: headers["Content-Type"] });
      if (!firstKey) firstKey = token;
      if (token !== firstKey && !failedOnce) {
        failedOnce = true;
        return response({ detail: "Upload interrupted; retry" }, 503);
      }
      return response(photo(token === firstKey ? "photo-a" : "photo-b"));
    }),
  );
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await waitFor(() =>
    expect(screen.getByLabelText("Submission file")).toBeEnabled(),
  );
  await user.upload(screen.getByLabelText("Submission file"), [
    new File(["photo-a"], "a.png", { type: "image/png" }),
    new File(["photo-b"], "b.png", { type: "image/png" }),
  ]);
  await user.click(screen.getByRole("button", { name: "Upload and extract" }));
  await screen.findByRole("alert");
  await user.click(screen.getByRole("button", { name: "Upload and extract" }));
  await screen.findByRole("heading", { name: "Arrange pages for one student" });
  expect(attempts).toHaveLength(3);
  expect(attempts[1]).toEqual(attempts[2]);
  expect(attempts.filter((a) => a.key === firstKey)).toHaveLength(1);
  expect(
    screen.queryByRole("heading", { name: "Answers to review" }),
  ).not.toBeInTheDocument();
  await user.click(
    screen.getByRole("button", {
      name: "Apply layout and start fresh mapping",
    }),
  );
  await screen.findByRole("heading", { name: "Answers to review" });
  expect(layout).toMatchObject({
    pages: [
      { document_id: "photo-a", page: 1, rotation: 0 },
      { document_id: "photo-b", page: 1, rotation: 0 },
    ],
  });
  expect(
    screen.getByRole("button", { name: "Add paper for grading" }),
  ).toBeDisabled();
});

it("uploads a DOCX with the correct MIME and clearly labels its reflowed text preview", async () => {
  mockServer({ mime: DOCX_MIME });
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await waitFor(() =>
    expect(screen.getByLabelText("Submission file")).toBeEnabled(),
  );
  await user.upload(
    screen.getByLabelText("Submission file"),
    new File(["synthetic-package"], "answer.docx", { type: DOCX_MIME }),
  );
  await user.click(screen.getByRole("button", { name: "Upload and extract" }));
  await screen.findByRole("heading", { name: "Answers to review" });
  expect(screen.getByAltText("DOCX text preview page 1")).toHaveAttribute(
    "src",
    "/api/v1/documents/doc/pages/1/preview",
  );
  expect(
    screen.getByRole("link", { name: "Download original DOCX" }),
  ).toHaveAttribute("href", "/api/v1/documents/doc/source");
  expect(
    screen.queryByRole("heading", { name: "Arrange pages for one student" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Add paper for grading" }),
  ).toBeDisabled();
  expect(screen.getByLabelText("Reflowed DOCX page")).toBeInTheDocument();
});

function savedReading(documentId = "doc") {
  return {
    id: "reading",
    document_id: documentId,
    question_id: "Q1",
    page: 1,
    bbox: [0.1, 0.1, 0.8, 0.6] as [number, number, number, number],
    model: "mock-model",
    status: "COMPLETED",
    error_code: null,
    actual_cost_usd: "0.001",
    reserved_cost_usd: "0",
    proposal: {
      text: "Method = [unclear]",
      status: "ambiguous" as const,
      notes: "Check the symbol",
      uncertainties: [{ quote: "[unclear]", description: "Symbol unclear" }],
      flags: ["HUMAN_TRANSCRIPTION_CHECK_REQUIRED"],
    },
  };
}

it("shows saved AI text beside its question and opens an unconfirmed review without another reading call", async () => {
  const server = mockServer({ unreadable: true });
  server.document.reading_suggestions = [savedReading()];
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  expect(screen.getByText("Draft answer · page 1")).toBeInTheDocument();
  expect(screen.getByText("Method = [unclear]")).toBeInTheDocument();
  expect(screen.getByLabelText("Q1 document answer status")).toHaveValue(
    "ambiguous",
  );
  await user.click(screen.getByRole("button", { name: "Check Q1 · page 1" }));
  expect(screen.getByLabelText("Transcribed answer")).toHaveValue(
    "Method = [unclear]",
  );
  expect(
    screen.getByRole("checkbox", { name: /I checked this answer against/ }),
  ).not.toBeChecked();
  expect(
    screen.getByRole("button", { name: "Save checked answer" }),
  ).toBeDisabled();
  expect(
    vi
      .mocked(fetch)
      .mock.calls.some(
        ([path, options]) =>
          String(path).endsWith("/transcription-requests") &&
          options?.method === "POST",
      ),
  ).toBe(false);
});

it("opens the earlier identical upload with readings instead of reading the file again", async () => {
  const server = mockServer({ unreadable: true });
  server.document.identical_read_upload = {
    document_id: "older",
    reading_count: 1,
  };
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  await user.click(screen.getByRole("button", { name: "Open saved answers" }));
  await screen.findByRole("button", { name: "Check Q1 · page 1" });
  await user.click(screen.getByRole("button", { name: "Check Q1 · page 1" }));
  expect(screen.getByLabelText("Transcribed answer")).toHaveValue(
    "Method = [unclear]",
  );
  expect(
    screen.getByAltText("Exact crop sent for transcription"),
  ).toHaveAttribute("src", "/api/v1/transcription-requests/reading/crop");
});

it("restores previously human-checked readings on reopening without confirming page mappings", async () => {
  const server = mockServer({ unreadable: true });
  server.document.checked_readings = [
    {
      id: "checked",
      document_id: "doc",
      question_id: "Q1",
      page: 1,
      bbox: [0.1, 0.1, 0.8, 0.6],
      text: "Verified answer",
      status: "answered",
      ai_request_id: "reading",
      reason: "Checked the original",
    },
  ];
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  expect(screen.getByLabelText("Q1 document answer status")).toHaveValue(
    "answered",
  );
  expect(
    screen.getByText(/Checked answer · Verified answer/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/Checked answer · Verified answer/).closest("article"),
  ).toHaveClass("answer-card--checked");
  expect(
    screen.getByRole("button", { name: "Add paper for grading" }),
  ).toBeDisabled();
});

it("explains an unread Q1 and opens existing answers even when other questions already have drafts", async () => {
  const server = mockServer({ unreadable: true });
  server.document.questions.push({ id: "Q2", max_points: "2" });
  server.document.suggested_answers.push({
    question_id: "Q2",
    status: "ambiguous",
    ranges: [],
  });
  server.document.reading_suggestions = [
    { ...savedReading(), question_id: "Q2" },
  ];
  server.document.identical_read_upload = {
    document_id: "older",
    reading_count: 2,
    additional_answers: [{ question_id: "Q1", page: 1 }],
  };
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  expect(
    screen.getByText("Q1 has not been read").closest("article"),
  ).toHaveClass("answer-card--help");
  expect(screen.queryByText("(No mapped text)")).not.toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: "Open saved Q1 answers" }),
  );
  await screen.findByRole("button", { name: "Check Q1 · page 1" });
  expect(screen.queryByText("Q1 has not been read")).not.toBeInTheDocument();
  expect(
    vi
      .mocked(fetch)
      .mock.calls.filter(([, init]) => init?.method === "POST")
      .every(
        ([path]) => String(path) === "/api/v1/assignments/assignment/documents",
      ),
  ).toBe(true);
});

it("keeps a partly read question flagged even after its available page has been checked", async () => {
  const server = mockServer({ unreadable: true });
  server.document.reading_suggestions = [savedReading()];
  server.document.identical_read_upload = {
    document_id: "older",
    reading_count: 2,
    additional_answers: [{ question_id: "Q1", page: 2 }],
  };
  server.document.checked_readings = [
    {
      id: "checked",
      document_id: "doc",
      question_id: "Q1",
      page: 1,
      bbox: savedReading().bbox,
      text: "Verified first part",
      status: "answered",
      ai_request_id: "reading",
      reason: "Checked the first page",
    },
  ];
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  const warning = screen.getByText("Part of this answer has not been read");
  expect(warning.closest("article")).toHaveClass("answer-card--help");
  expect(warning.closest("article")).not.toHaveClass("answer-card--checked");
  expect(screen.getByText("Still needs reading: page 2.")).toBeInTheDocument();
});

it("requires a fresh final confirmation when a page review changes", async () => {
  mockServer();
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  await confirmPages(user);
  const button = screen.getByRole("button", { name: "Add paper for grading" });
  expect(button).toBeEnabled();
  await user.selectOptions(
    screen.getByLabelText("Page 2 review"),
    "needs_review",
  );
  expect(button).toBeDisabled();
  expect(screen.getByText(/will stay flagged for review/)).toBeInTheDocument();
  expect(button).toHaveAccessibleDescription(/Tick the final confirmation/);
  await user.click(
    screen.getByRole("checkbox", { name: /I checked every page/ }),
  );
  expect(button).toBeEnabled();
});

it("shows unsaved AI drafts as a separate reminder and opens their checking form without charging", async () => {
  const server = mockServer({ unreadable: true });
  server.document.reading_suggestions = [savedReading()];
  const user = userEvent.setup();
  render(<Harness refresh={async () => {}} />);
  await upload(user);
  expect(
    screen.getByText("1 draft answer is not saved as checked text."),
  ).toBeInTheDocument();
  await confirmPages(user);
  expect(
    screen.getByRole("button", { name: "Add paper for grading" }),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Add paper for grading" }),
  ).toHaveAccessibleDescription(/Check and save/);
  await user.click(
    screen.getByRole("button", { name: "Check next draft answer" }),
  );
  expect(screen.getByLabelText("Transcribed answer")).toHaveValue(
    "Method = [unclear]",
  );
  expect(
    screen.getByRole("checkbox", { name: /I checked this answer against/ }),
  ).not.toBeChecked();
  expect(server.body()).toBeNull();
  expect(
    vi
      .mocked(fetch)
      .mock.calls.some(
        ([path, options]) =>
          String(path).endsWith("/transcription-requests") &&
          options?.method === "POST",
      ),
  ).toBe(false);
});
