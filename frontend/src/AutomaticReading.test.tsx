import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import AutomaticReading from "./AutomaticReading";
import type { PDFDocument, RecognitionJob } from "./api";

afterEach(() => vi.unstubAllGlobals());

const job: RecognitionJob = {
  id: "reading-job",
  document_id: "paper",
  revision: 1,
  status: "QUEUED",
  spend_cap_usd: "0.50",
  known_cost_usd: "0",
  held_cost_usd: "0",
  budget_used_usd: "0",
  provider_call_count: 0,
  error_code: null,
  progress: {
    completed_pages: 0,
    page_count: 2,
    page_index: 0,
    phase: "layout",
    tier: 1,
    flags: [],
  },
};

const document: PDFDocument = {
  id: "paper",
  revision: 1,
  state: "MAPPING_REQUIRED",
  sha256: "a".repeat(64),
  rubric_version_id: "rubric",
  extraction: { pages: [], flags: [] },
  mapping_flags: [],
  suggested_answers: [],
  questions: [],
  submission_id: null,
  vision_enabled: true,
  transcription_request_limit_usd: "1",
};

it("requires consent once, starts a durable job, and refreshes drafts without confirming answers", async () => {
  const writes: { path: string; body: Record<string, unknown> }[] = [];
  const ready = {
    ...job,
    status: "REVIEW_REQUIRED",
    known_cost_usd: "0.01",
    progress: { ...job.progress, completed_pages: 2 },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        writes.push({ path, body: JSON.parse(String(init.body)) });
        return new Response(JSON.stringify(job));
      }
      return new Response(
        JSON.stringify({ ...document, recognition_job: ready }),
      );
    }),
  );
  const update = vi.fn();
  const perform = async (task: () => Promise<void>) => task();
  render(
    <AutomaticReading
      document={document}
      busy={false}
      perform={perform}
      onUpdate={update}
    />,
  );
  const start = screen.getByRole("button", { name: "Read paper" });
  expect(start).toBeDisabled();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByLabelText("I allow paid AI reading within this limit."),
  );
  expect(start).toBeDisabled();
  fireEvent.click(
    screen.getByLabelText("I have permission to send this paper to OpenAI."),
  );
  fireEvent.click(start);
  await screen.findByText("Your answers are ready to review");
  expect(update).toHaveBeenCalledWith(
    expect.objectContaining({ state: "MAPPING_REQUIRED" }),
  );
  expect(writes).toHaveLength(1);
  expect(writes[0].path).toBe("/api/v1/documents/paper/recognition-jobs");
  expect(writes[0].body).toMatchObject({
    allow_live: true,
    content_authorized: true,
    spend_cap_usd: "0.5",
  });
  expect(
    screen.queryByRole("button", { name: "Read paper" }),
  ).not.toBeInTheDocument();
});

it("resumes polling an existing job without paid writes and displays budget stops plainly", async () => {
  const fetcher = vi.fn(
    async () =>
      new Response(
        JSON.stringify({
          ...document,
          recognition_job: {
            ...job,
            status: "REVIEW_REQUIRED",
            held_cost_usd: "0.02",
            progress: {
              ...job.progress,
              flags: [{ page: 2, code: "BUDGET_LIMIT" }],
            },
          },
        }),
      ),
  );
  vi.stubGlobal("fetch", fetcher);
  const update = vi.fn();
  render(
    <AutomaticReading
      document={{ ...document, recognition_job: job }}
      busy={false}
      perform={async (task) => task()}
      onUpdate={update}
    />,
  );
  await screen.findByText(/The reading budget was reached/);
  expect(screen.getByText(/awaiting confirmation/)).toBeInTheDocument();
  expect(screen.getByText("Pages to check: 2.")).toBeInTheDocument();
  await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
  expect(
    fetcher.mock.calls.every(
      (call) => call.length === 0 || !String(call).includes("POST"),
    ),
  ).toBe(true);
});

it("marks unread answers prominently after processing ends and offers page navigation without a paid retry", async () => {
  const onPageSelect = vi.fn();
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  render(
    <AutomaticReading
      document={{
        ...document,
        questions: [{ id: "Q1", max_points: "20" }],
        recognition_job: {
          ...job,
          status: "REVIEW_REQUIRED",
          progress: {
            ...job.progress,
            completed_pages: 2,
            flags: [{ page: 1, code: "QUESTION_MAPPING_NEEDS_REVIEW" }],
          },
        },
      }}
      busy={false}
      perform={async (task) => task()}
      onUpdate={vi.fn()}
      onPageSelect={onPageSelect}
    />,
  );
  expect(
    screen.getByRole("heading", { name: "Some answers have not been read" }),
  ).toBeInTheDocument();
  expect(screen.getByText("Needs your help")).toHaveClass("review-badge--help");
  expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  expect(
    screen.getByText("Reading details and budget").closest("details"),
  ).not.toHaveAttribute("open");
  fireEvent.click(screen.getByRole("button", { name: "View page 1" }));
  expect(onPageSelect).toHaveBeenCalledWith(1);
  expect(fetcher).not.toHaveBeenCalled();
});
