import { afterEach, expect, it, vi } from "vitest";
import { api } from "./api";
import type { AutomaticExam, PDFDocument } from "./api";
import { selectBulkPapers, uploadBulkPapers } from "./bulkUpload";

afterEach(() => vi.restoreAllMocks());
const pdf = (name = "student.pdf") =>
  new File(["pdf"], name, { type: "application/pdf" });

it("bounds the selection and gives duplicate filenames independent identities", () => {
  const papers = selectBulkPapers([pdf(), pdf()], 20, 100);
  expect(papers[0].jobKey).not.toBe(papers[1].jobKey);
  expect(() =>
    selectBulkPapers(
      Array.from({ length: 101 }, () => pdf()),
      20,
      1000,
    ),
  ).toThrow("100 PDFs");
  expect(() => selectBulkPapers([pdf("source.py")], 20, 100)).toThrow(
    "PDF files",
  );
  expect(() => selectBulkPapers([pdf()], 2, 100)).toThrow("too large");
  expect(() => selectBulkPapers([pdf(), pdf()], 20, 5)).toThrow("fewer PDFs");
});

it("keeps successful papers, retries failed starts with the same keys and source, and pins routing", async () => {
  const papers = selectBulkPapers(
    [pdf("alice.pdf"), pdf("bob.pdf"), pdf("carol.pdf")],
    100,
    1000,
  );
  const upload = vi
    .spyOn(api, "uploadDocument")
    .mockImplementation(
      async (_path, file) => ({ id: file.name }) as PDFDocument,
    );
  let failed = false;
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, _method, body) => {
      if (path.includes("bob.pdf") && !failed) {
        failed = true;
        throw new Error("Connection lost");
      }
      return {
        id: (body as { idempotency_key: string }).idempotency_key,
      } as AutomaticExam;
    });
  const accepted = vi.fn();
  const progress = vi.fn();
  const initial = await uploadBulkPapers(
    "assignment",
    papers,
    {
      model_profile: "typed-economy",
      grading_style: "normal",
      spend_cap_usd: "0.5",
    },
    progress,
    accepted,
  );
  expect(initial.map((p) => p.state)).toEqual(["queued", "error", "queued"]);
  expect(accepted).toHaveBeenCalledTimes(2);
  expect(initial[1].document?.id).toBe("bob.pdf");
  const retry = await uploadBulkPapers(
    "assignment",
    initial,
    { model_profile: "auto", grading_style: "lenient" },
    progress,
    accepted,
  );
  expect(retry.every((p) => p.job)).toBe(true);
  expect(upload).toHaveBeenCalledTimes(3);
  expect(json).toHaveBeenCalledTimes(4);
  expect(json.mock.calls[1]).toEqual(json.mock.calls[3]);
  expect(json.mock.calls[3][2]).toEqual(
    expect.objectContaining({
      pseudonym: "bob.pdf",
      model_profile: "typed-economy",
      grading_style: "normal",
      spend_cap_usd: "0.5",
    }),
  );
});

it("replays the upload key when the upload response is lost without blocking other PDFs", async () => {
  const papers = selectBulkPapers(
    [pdf("alice.pdf"), pdf("bob.pdf")],
    100,
    1000,
  );
  const upload = vi
    .spyOn(api, "uploadDocument")
    .mockRejectedValueOnce(new Error("Timeout"))
    .mockResolvedValue({ id: "doc" } as PDFDocument);
  vi.spyOn(api, "json").mockResolvedValue({ id: "job" } as AutomaticExam);
  const first = await uploadBulkPapers(
    "assignment",
    papers,
    {},
    () => {},
    () => {},
  );
  expect(first.map((p) => p.state)).toEqual(["error", "queued"]);
  await uploadBulkPapers(
    "assignment",
    first,
    {},
    () => {},
    () => {},
  );
  expect(upload).toHaveBeenCalledTimes(3);
  expect(upload.mock.calls[0]).toEqual(upload.mock.calls[2]);
});
