import type { Submission } from "./api";
import { readable } from "./api";

export const canGrade = (submission: Submission) =>
  ["READY", "FAILED"].includes(submission.status) && !submission.grading_run_id;
export const canResumeGrading = (submission: Submission) =>
  !!submission.grading_run_id &&
  ["READY", "FAILED"].includes(submission.status);
export const needsReview = (submission: Submission) =>
  ["REVIEW_REQUIRED", "READY_FOR_APPROVAL"].includes(submission.status);
export const isApproved = (submission: Submission) =>
  ["APPROVED", "EXPORTED"].includes(submission.status);

export const statusLabel = (status: string) =>
  ({
    READY: "Ready to grade",
    FAILED: "Needs retry",
    GRADING: "Grading in progress",
    REVIEW_REQUIRED: "Needs review",
    READY_FOR_APPROVAL: "Ready for approval",
    APPROVED: "Approved",
    EXPORTED: "Exported",
  })[status] ?? readable(status);
export const statusTone = (status: string) =>
  ["APPROVED", "EXPORTED"].includes(status)
    ? "success"
    : status === "FAILED"
      ? "danger"
      : ["REVIEW_REQUIRED", "READY_FOR_APPROVAL"].includes(status)
        ? "warning"
        : status === "GRADING"
          ? "progress"
          : "info";

export const gradingStateLabel = (status: string) =>
  ({
    QUEUED: "Waiting to grade",
    GRADING: "Grading",
    PROCESSING: "Grading",
    COMPLETED: "Ready to review",
    SUCCEEDED: "Ready to review",
    FAILED: "Needs another try",
    CANCELLED: "Stopped",
    PARTIAL: "Some papers need another try",
  })[status] ?? readable(status);
