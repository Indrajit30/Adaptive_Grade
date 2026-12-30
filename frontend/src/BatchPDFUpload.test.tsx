import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import BatchPDFUpload from "./BatchPDFUpload";
import { api } from "./api";
import type { IntakeBatch, IntakeJob } from "./api";

afterEach(() => vi.restoreAllMocks());

const props = () => ({
  assignmentId: "assignment",
  rubricId: "rubric",
  maxFileBytes: 20 * 1024 * 1024,
  maxBatchBytes: 200 * 1024 * 1024,
  busy: false,
  openMapping: vi.fn(),
  showGrades: vi.fn(),
});
const item = (id: string, status = "AWAITING_UPLOAD"): IntakeJob => ({
  id,
  client_key: id,
  display_name: `${id}.pdf`,
  pseudonym: "",
  expected_size: 14,
  revision: 1,
  status,
  stage: status,
  review_stage: "mapping",
  document_id: null,
  submission_id: null,
  attempt_count: 0,
  error_code: null,
  error_message: null,
});
const batch = (jobs: IntakeJob[]): IntakeBatch => ({
  id: "batch",
  rubric_version_id: "rubric",
  status: "REVIEW_REQUIRED",
  counts: {},
  extraction_finished: jobs.filter((j) =>
    ["SUCCEEDED", "FAILED", "CANCELLED"].includes(j.status),
  ).length,
  worker_enabled: true,
  jobs,
});
const file = (name: string) =>
  new File(["%PDF-synthetic"], name, { type: "application/pdf" });

it("keeps other uploads moving after one fails and opens each mapping separately", async () => {
  const options = props();
  let saved: IntakeBatch | null = null;
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method, body) => {
      if (path === "/assignments/assignment/intake-batches") {
        if (method === "POST") {
          const data = body as {
            files: {
              client_key: string;
              display_name: string;
              pseudonym: string;
            }[];
          };
          saved = batch(
            data.files.map((f, i) => ({ ...item(String(i)), ...f })),
          );
          return structuredClone(saved);
        }
        return saved
          ? [{ id: "batch", created_at: "2026-12-24T00:00:00Z" }]
          : [];
      }
      if (path === "/intake-batches/batch") return structuredClone(saved);
      throw new Error(`Unexpected ${path}`);
    });
  const upload = vi.spyOn(api, "uploadPDF").mockImplementation(async (path) => {
    if (path.includes("/0/"))
      throw new Error("Connection interrupted; resume this file");
    saved!.jobs[1] = {
      ...saved!.jobs[1],
      status: "SUCCEEDED",
      stage: "REVIEW_REQUIRED",
      document_id: "doc-second",
      attempt_count: 1,
    };
    return saved!.jobs[1];
  });
  const user = userEvent.setup();
  render(<BatchPDFUpload {...options} />);
  await user.upload(screen.getByLabelText("PDF files"), [
    file("first.pdf"),
    file("second.pdf"),
  ]);
  await user.type(
    screen.getByLabelText("Student label for file 2"),
    "student-2",
  );
  await user.click(screen.getByRole("button", { name: "Upload batch" }));
  await screen.findByText("Connection interrupted; resume this file");
  expect(upload).toHaveBeenCalledTimes(2);
  await user.click(
    await screen.findByRole("button", { name: "Review mapping: second.pdf" }),
  );
  expect(options.openMapping).toHaveBeenCalledWith("doc-second", "student-2");
  expect(
    json.mock.calls.some(
      ([path]) => path.includes("/runs") || path.includes("/confirm"),
    ),
  ).toBe(false);
});

it("reopens persistent progress and resumes a missing file without reuploading completed papers", async () => {
  const options = props();
  const saved = batch([
    {
      ...item("done", "SUCCEEDED"),
      stage: "REVIEW_REQUIRED",
      document_id: "doc-done",
      attempt_count: 1,
    },
    item("missing"),
    {
      ...item("failed", "FAILED"),
      revision: 4,
      attempt_count: 1,
      error_message: "PDF was malformed",
    },
  ]);
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method, body) => {
      if (path === "/assignments/assignment/intake-batches")
        return [{ id: "batch", created_at: "2026-12-24T00:00:00Z" }];
      if (path === "/intake-batches/batch") return structuredClone(saved);
      if (path === "/intake-jobs/failed/actions") {
        expect(method).toBe("POST");
        expect(body).toMatchObject({ action: "retry", expected_revision: 4 });
        saved.jobs[2] = {
          ...saved.jobs[2],
          status: "QUEUED",
          stage: "QUEUED",
          revision: 5,
        };
        return saved.jobs[2];
      }
      if (path === "/intake-jobs/failed")
        return {
          ...saved.jobs[2],
          attempts: [
            { number: 1, status: "FAILED", error_code: "INVALID_PDF" },
          ],
        };
      throw new Error(`Unexpected ${path}`);
    });
  const upload = vi.spyOn(api, "uploadPDF").mockImplementation(async () => {
    saved.jobs[1] = { ...saved.jobs[1], status: "QUEUED", stage: "QUEUED" };
    return saved.jobs[1];
  });
  const user = userEvent.setup();
  render(<BatchPDFUpload {...options} />);
  await user.upload(
    await screen.findByLabelText("Resume file for missing.pdf"),
    file("missing.pdf"),
  );
  await waitFor(() => expect(upload).toHaveBeenCalledOnce());
  expect(upload.mock.calls[0][0]).toBe("/intake-jobs/missing/file");
  await user.click(
    await screen.findByRole("button", { name: "Retry failed.pdf" }),
  );
  await waitFor(() =>
    expect(
      screen.queryByRole("button", { name: "Retry failed.pdf" }),
    ).not.toBeInTheDocument(),
  );
  await user.click(screen.getByRole("button", { name: "History: failed.pdf" }));
  await screen.findByText("Attempt 1: failed (INVALID_PDF)");
  expect(
    json.mock.calls.filter(([, method]) => method === "POST"),
  ).toHaveLength(1);
  expect(upload).toHaveBeenCalledOnce();
});

it("reuses its manifest after an uncertain create response", async () => {
  let attempts = 0;
  const manifests: unknown[] = [];
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method, body) => {
      if (
        path === "/assignments/assignment/intake-batches" &&
        method === "POST"
      ) {
        manifests.push(body);
        if (++attempts === 1) throw new Error("Lost create response");
        return batch([]);
      }
      if (path === "/intake-batches/batch") return batch([]);
      return [];
    });
  const user = userEvent.setup();
  render(<BatchPDFUpload {...props()} />);
  await user.upload(screen.getByLabelText("PDF files"), file("one.pdf"));
  await user.click(screen.getByRole("button", { name: "Upload batch" }));
  await screen.findByText("Lost create response");
  expect(screen.getByLabelText("PDF files")).toBeDisabled();
  await user.click(
    screen.getByRole("button", { name: "Resume selected uploads" }),
  );
  await waitFor(() => expect(manifests).toHaveLength(2));
  expect(manifests[0]).toEqual(manifests[1]);
  expect(json).toHaveBeenCalled();
});
