import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import RecoveryInspection from "./RecoveryInspection";
import type { Detail, Grades } from "./api";

it.each(["typed", "image", "docx"])(
  "lets a recovery copy inspect %s grades without exposing writing actions",
  async (kind) => {
    const detail: Detail = {
      id: "assignment",
      course_id: "course",
      title: "Recovered quiz",
      status: "APPROVED",
      max_points: "2",
      budget_limit_usd: "1",
      recovery_read_only: true,
      rubrics: [],
      submissions: [
        {
          id: "paper",
          pseudonym: "Saved student",
          status: "APPROVED",
          revision: 1,
          rubric_version_id: "rubric",
        },
      ],
    };
    const grades: Grades = {
      ...detail.submissions[0],
      questions: [
        {
          source:
            kind !== "typed"
              ? { kind, document_id: "image-doc", page_count: 1 }
              : undefined,
          question_id: "Q1",
          answer_text: "Saved answer",
          answer_status: "answered",
          max_points: "2",
          points: "2",
          state: "VALIDATED",
          criteria: [
            { id: "method", points: "2", reason: "Checked", evidence: [] },
          ],
          review: null,
          attempts: [],
        },
      ],
      total: "2",
      max_points: "2",
      run_id: "run",
      simulated: true,
    };
    const openSubmission = vi.fn();
    const user = userEvent.setup();
    render(
      <RecoveryInspection
        detail={detail}
        grades={grades}
        busy={false}
        openSubmission={openSubmission}
      />,
    );
    expect(screen.getByText(/Read-only recovery copy/)).toBeInTheDocument();
    expect(screen.getByText("Saved answer")).toBeInTheDocument();
    if (kind !== "typed") {
      expect(
        screen.getByAltText(
          kind === "docx"
            ? "DOCX text preview page 1"
            : "Original image page 1",
        ),
      ).toHaveAttribute("src", "/api/v1/documents/image-doc/pages/1/preview");
      expect(
        screen.getByRole("link", {
          name:
            kind === "docx"
              ? "Download original DOCX"
              : "Download original image",
        }),
      ).toBeInTheDocument();
    }
    await user.click(screen.getByRole("button", { name: /Saved student/ }));
    expect(openSubmission).toHaveBeenCalledWith("paper");
    expect(
      screen.queryByRole("button", {
        name: /^(Approve final grade|Grade selected|Save draft|Export approved)/,
      }),
    ).not.toBeInTheDocument();
  },
);
