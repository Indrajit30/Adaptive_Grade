import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import GradingProgress from "./GradingProgress";
import { api } from "./api";
import type { BackgroundRun, GradingJob } from "./api";

afterEach(() => vi.restoreAllMocks());
const job = (id: string, status = "QUEUED"): GradingJob => ({
  id,
  submission_id: `paper-${id}`,
  pseudonym: `Student ${id}`,
  status,
  submission_status:
    status === "SUCCEEDED"
      ? "REVIEW_REQUIRED"
      : status === "FAILED"
        ? "FAILED"
        : "GRADING",
  revision: 2,
  attempt_count: 1,
  recovery_count: 0,
  error_code: null,
  error_message: null,
});
const run = (jobs: GradingJob[]): BackgroundRun => ({
  id: "run",
  revision: 3,
  status: "PARTIAL",
  mode: "background_offline",
  actual_cost_usd: "0",
  simulated: true,
  submission_ids: jobs.map((j) => j.submission_id),
  jobs,
  counts: {},
  finished: jobs.filter((j) =>
    ["FAILED", "SUCCEEDED", "CANCELLED"].includes(j.status),
  ).length,
  worker_enabled: true,
});
const options = () => ({
  assignmentId: "assignment",
  initialRunId: "",
  busy: false,
  refreshSubmissions: vi.fn(async () => {}),
  openResults: vi.fn(),
});

it("reopens saved grading, retries one failed paper and leaves successful results alone", async () => {
  const state = run([job("good", "SUCCEEDED"), job("bad", "FAILED")]);
  state.jobs[1].error_message = "Check source before retrying";
  const request = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method, body) => {
      if (path === "/assignments/assignment/grading-runs")
        return [{ id: "run", created_at: "2026-12-24T00:00:00Z" }];
      if (path === "/runs/run") return structuredClone(state);
      if (path === "/grading-jobs/bad/actions") {
        expect(method).toBe("POST");
        expect(body).toMatchObject({ action: "retry", expected_revision: 2 });
        state.revision++;
        state.jobs[1].status = "QUEUED";
        state.jobs[1].submission_status = "GRADING";
        return state.jobs[1];
      }
      throw new Error(`Unexpected ${path}`);
    });
  const props = options();
  const user = userEvent.setup();
  render(<GradingProgress {...props} />);
  await screen.findByRole("button", { name: "Review results: Student good" });
  await user.click(
    screen.getByRole("button", { name: "Retry grading: Student bad" }),
  );
  await waitFor(() =>
    expect(
      screen.queryByRole("button", { name: "Retry grading: Student bad" }),
    ).not.toBeInTheDocument(),
  );
  await user.click(
    screen.getByRole("button", { name: "Review results: Student good" }),
  );
  expect(props.openResults).toHaveBeenCalledWith("paper-good");
  expect(
    request.mock.calls.filter(([, method]) => method === "POST"),
  ).toHaveLength(1);
  expect(props.refreshSubmissions).toHaveBeenCalled();
});

it("cancels unfinished work with the displayed run revision and exposes history", async () => {
  const state = run([job("pending")]);
  const request = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method, body) => {
      if (path === "/assignments/assignment/grading-runs") return [];
      if (path === "/runs/run") return structuredClone(state);
      if (path === "/runs/run/cancel") {
        expect(body).toMatchObject({ action: "cancel", expected_revision: 3 });
        state.status = "CANCELLED";
        state.jobs[0].status = "CANCELLED";
        state.jobs[0].submission_status = "READY";
        return state;
      }
      if (path === "/grading-jobs/pending")
        return {
          ...state.jobs[0],
          attempts: [
            { number: 1, status: "CANCELLED", error_code: "USER_CANCELLED" },
          ],
        };
      throw new Error(`Unexpected ${path} ${method}`);
    });
  const user = userEvent.setup();
  render(<GradingProgress {...options()} initialRunId="run" />);
  await screen.findByRole("status");
  await user.click(screen.getByText("Earlier grading sessions"));
  await user.click(
    await screen.findByRole("button", { name: "Cancel unfinished papers" }),
  );
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Cancel unfinished papers" }),
    ).toBeDisabled(),
  );
  await user.click(
    screen.getByRole("button", { name: "Grading history: Student pending" }),
  );
  await screen.findByText("Attempt 1: cancelled (USER_CANCELLED)");
  expect(
    request.mock.calls.some(
      ([path, method]) => path === "/runs/run/cancel" && method === "POST",
    ),
  ).toBe(true);
});

it.each([true, false])(
  "only advances to review for a completed session started here: %s",
  async (startedHere) => {
    const state = { ...run([job("done", "SUCCEEDED")]), status: "COMPLETED" };
    vi.spyOn(api, "json").mockImplementation(async (path) =>
      path.includes("grading-runs")
        ? [{ id: "run", created_at: "2026-12-26" }]
        : state,
    );
    const advance = vi.fn();
    render(
      <GradingProgress
        {...options()}
        initialRunId={startedHere ? "run" : ""}
        onComplete={advance}
      />,
    );
    if (!startedHere) {
      const user = userEvent.setup();
      await user.click(await screen.findByText("Earlier grading sessions"));
      await user.click(
        screen.getByRole("button", { name: "View saved grading" }),
      );
    }
    await screen.findByText(/Ready to review · 1 of 1/);
    await waitFor(() =>
      expect(advance).toHaveBeenCalledTimes(startedHere ? 1 : 0),
    );
  },
);
