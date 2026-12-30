import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { api } from "./api";
import type { Detail, Fixtures, Run } from "./api";
import Submissions from "./Submissions";

function detail(enabled: boolean): Detail {
  return {
    id: "assignment",
    course_id: "course",
    title: "Math quiz",
    max_points: "4",
    budget_limit_usd: "1",
    run_budget_limit_usd: "1",
    status: "APPROVED",
    live_grading_enabled: enabled,
    openai_model: "gpt-6.2-sol",
    rubrics: [
      {
        id: "rubric",
        version_no: 1,
        revision: 1,
        state: "APPROVED",
        rubric: { max_points: "4", questions: [] },
      },
    ],
    submissions: [
      {
        id: "submission",
        pseudonym: "student-1",
        status: "READY",
        revision: 1,
        rubric_version_id: "rubric",
      },
    ],
  };
}

const sample: Fixtures["submission"] = { pseudonym: "unused", answers: [] };

it("requires both per-run acknowledgements before an OpenAI run", async () => {
  const user = userEvent.setup();
  const job: Run & { submission_ids: string[] } = {
    id: "run",
    status: "COMPLETED",
    simulated: false,
    actual_cost_usd: "0.001",
    submission_ids: ["submission"],
  };
  const request = vi.spyOn(api, "json").mockResolvedValue(job);
  render(
    <Submissions
      detail={detail(true)}
      sample={sample}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
      showGrades={async () => {}}
      onRun={async () => {}}
    />,
  );
  await user.click(screen.getByRole("checkbox", { name: "Select student-1" }));
  await user.click(screen.getByText("Grading options"));
  await user.selectOptions(screen.getByLabelText("Grading mode"), "openai");
  const grade = screen.getByRole("button", { name: "Grade selected (1)" });
  expect(grade).toBeDisabled();
  await user.click(
    screen.getByRole("checkbox", { name: /I authorize paid AI grading/ }),
  );
  expect(grade).toBeDisabled();
  await user.click(
    screen.getByRole("checkbox", { name: /This material is synthetic/ }),
  );
  expect(grade).toBeEnabled();
  await user.click(grade);
  expect(request).toHaveBeenCalledWith(
    "/assignments/assignment/runs",
    "POST",
    expect.objectContaining({
      provider: "openai",
      allow_live: true,
      content_authorized: true,
      spend_cap_usd: "1",
    }),
  );
});

it("keeps the paid provider unavailable when the backend kill switch is off", async () => {
  const user = userEvent.setup();
  render(
    <Submissions
      detail={detail(false)}
      sample={sample}
      busy={false}
      perform={(task) => task()}
      refresh={async () => {}}
      showGrades={async () => {}}
      onRun={async () => {}}
    />,
  );
  await user.click(screen.getByText("Grading options"));
  expect(
    screen.getByRole("option", { name: /AI grading · disabled/ }),
  ).toBeDisabled();
  expect(screen.getByLabelText("Grading mode")).toHaveValue("fake");
});
