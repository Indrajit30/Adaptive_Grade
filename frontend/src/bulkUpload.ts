import { api, key } from "./api";
import type { AutomaticExam, PDFDocument } from "./api";

export interface BulkPaper {
  file: File;
  uploadKey: string;
  jobKey: string;
  document?: PDFDocument;
  job?: AutomaticExam;
  options?: Record<string, unknown>;
  state: "ready" | "uploading" | "queued" | "error";
  error?: string;
}

export function selectBulkPapers(
  files: File[],
  maxFile: number,
  maxBatch: number,
): BulkPaper[] {
  if (files.length > 100) throw new Error("Select up to 100 PDFs at a time.");
  if (files.some((file) => !/\.pdf$/i.test(file.name) || !file.size))
    throw new Error("Select non-empty PDF files, one per student.");
  if (files.some((file) => file.size > maxFile))
    throw new Error("One PDF is too large. Choose a smaller file.");
  if (files.reduce((sum, file) => sum + file.size, 0) > maxBatch)
    throw new Error(
      "This selection is too large. Upload fewer PDFs at a time.",
    );
  return files.map((file) => ({
    file,
    uploadKey: key(),
    jobKey: key(),
    state: "ready",
  }));
}

// Stable per-file keys and pinned options make retries safe even if a response was lost.
// Accepted jobs run durably on the server; browser files are never put in local storage.
export async function uploadBulkPapers(
  assignmentId: string,
  papers: BulkPaper[],
  options: Record<string, unknown>,
  progress: (paper: BulkPaper) => void,
  accepted: (job: AutomaticExam) => void,
): Promise<BulkPaper[]> {
  const results: BulkPaper[] = [];
  for (const original of papers) {
    let paper = { ...original };
    if (paper.job) {
      results.push(paper);
      continue;
    }
    paper.options ??= {
      ...options,
      pseudonym: paper.file.name.trim().slice(0, 80),
      idempotency_key: paper.jobKey,
    };
    paper = { ...paper, state: "uploading", error: undefined };
    progress(paper);
    try {
      paper.document ??= await api.uploadDocument(
        `/assignments/${assignmentId}/documents`,
        paper.file,
        paper.uploadKey,
      );
      progress({ ...paper });
      paper.job = await api.json<AutomaticExam>(
        `/documents/${paper.document.id}/automatic-exams`,
        "POST",
        paper.options,
      );
      paper = { ...paper, state: "queued" };
      accepted(paper.job!);
    } catch (error) {
      paper = {
        ...paper,
        state: "error",
        error:
          error instanceof Error ? error.message : "Upload failed. Try again.",
      };
    }
    results.push(paper);
    progress(paper);
  }
  return results;
}
