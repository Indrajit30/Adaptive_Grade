import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import App from "./App";
import rubric from "../../fixtures/synthetic/rubric.json";
import submission from "../../fixtures/synthetic/submission.json";
import type { Detail, Grades } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function demoServer() {
  const detail: Detail = {
    id: "assignment",
    course_id: "course",
    title: "Statistics demo",
    kind: "exam",
    revision: 1,
    status: "DRAFT",
    max_points: "10.00",
    budget_limit_usd: "5",
    visual_grading_supported: true,
    automatic_grading_supported: true,
    rubrics: [
      { id: "rubric", revision: 1, version_no: 1, state: "DRAFT", rubric },
    ],
    submissions: [],
  };
  const grades: Grades = {
    id: "submission",
    pseudonym: "demo-001",
    status: "REVIEW_REQUIRED",
    revision: 3,
    rubric_version_id: "rubric",
    run_id: "run",
    total: null,
    max_points: "10.00",
    simulated: true,
    cost: {
      known_cost_usd: "0.02",
      held_cost_usd: "0",
      cost_basis: "usage_price_estimate",
      shared_rubric_setup_included: false,
    },
    questions: rubric.questions.map((q) => ({
      question_id: q.id,
      max_points: q.max_points,
      answer_text: submission.answers.find((a) => a.question_id === q.id)!.text,
      answer_status: "answered",
      state: q.id === "Q3" ? "NEEDS_REVIEW" : "VALIDATED",
      points: q.id === "Q3" ? null : q.max_points,
      criteria: q.criteria.map((c) => ({
        id: c.id,
        points: c.id === "interpretation" ? null : c.max_points,
        reason: "Synthetic proposal",
        evidence: [],
      })),
      review:
        q.id === "Q3"
          ? { id: "review", revision: 1, reason: "AMBIGUOUS_INTERPRETATION" }
          : null,
      attempts: [],
    })),
  };
  const fetcher = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).replace("/api/v1", "");
      const body =
        typeof init?.body === "string" && init.body.startsWith("{")
          ? JSON.parse(init.body)
          : {};
      const reply = (data: unknown, status = 200) =>
        new Response(JSON.stringify(data), {
          status,
          headers: { "Content-Type": "application/json" },
        });
      if (path === "/courses")
        return reply([{ id: "course", title: "Statistics 101" }]);
      if (path === "/assignments/assignment/automatic-exams") return reply([]);
      if (path === "/assignments/assignment/rubric-imports")
        return reply({ id: "scheme" });
      if (path === "/assignments/assignment/use-uploaded-rubric") {
        detail.rubrics[0].state = "APPROVED";
        return reply(detail.rubrics[0]);
      }
      if (path === "/assignments/assignment/documents")
        return reply({ id: "doc" });
      if (path === "/documents/doc/automatic-exams") {
        detail.submissions = [grades];
        return reply({
          id: "job",
          document_id: "doc",
          pseudonym: grades.pseudonym,
          status: "REVIEW_REQUIRED",
          submission_id: grades.id,
          known_cost_usd: "0.02",
          held_cost_usd: "0",
          spend_cap_usd: "0.5",
        });
      }
      if (path === "/demo-fixtures") return reply({ rubric, submission });
      if (path === "/assignments?course_id=course") return reply([detail]);
      if (path === "/assignments/assignment" && init?.method === "PATCH") {
        detail.max_points = body.max_points ?? detail.max_points;
        detail.revision = (detail.revision ?? 1) + 1;
        return reply(detail);
      }
      if (path === "/assignments/assignment") return reply(detail);
      if (path === "/rubrics/rubric/approve") {
        detail.rubrics[0].state = "APPROVED";
        detail.rubrics[0].revision++;
        detail.status = "APPROVED";
        return reply(detail.rubrics[0]);
      }
      if (path === "/assignments/assignment/submissions") {
        detail.submissions = [{ ...grades, status: "READY", revision: 1 }];
        return reply(detail.submissions[0], 201);
      }
      if (path === "/assignments/assignment/runs" || path === "/runs/run") {
        detail.submissions[0].status = grades.status;
        return reply({
          id: "run",
          status: "COMPLETED",
          actual_cost_usd: "0.00",
          simulated: true,
          submission_ids: ["submission"],
        });
      }
      if (path === "/submissions/submission/grades") return reply(grades);
      if (path === "/reviews/review/resolve") {
        expect(body.reason).toBe("Instructor checked the explanation");
        expect(body.criteria).toEqual([
          { id: "concept", points: "3.00" },
          { id: "interpretation", points: "1" },
        ]);
        grades.questions[2].review = null;
        grades.questions[2].state = "HUMAN_RESOLVED";
        grades.questions[2].points = "4.00";
        grades.questions[2].criteria[1].points = "1.00";
        grades.total = "9.00";
        grades.status = "READY_FOR_APPROVAL";
        grades.revision++;
        detail.submissions[0].status = grades.status;
        return reply(grades);
      }
      if (path === "/assignments/assignment/approved-grades.csv")
        return new Response("Paper name,Marks\r\ndemo-001,10.00\r\n", {
          headers: { "Content-Type": "text/csv" },
        });
      if (path === "/submissions/submission/approve") {
        expect(body.expected_revision).toBe(grades.revision);
        grades.status = "APPROVED";
        grades.revision++;
        detail.submissions[0].status = "APPROVED";
        return reply(grades);
      }
      return reply({ detail: `Unexpected route: ${path}` }, 404);
    },
  );
  vi.stubGlobal("fetch", fetcher);
  return { fetcher, detail, grades };
}

async function openAssessment(user: ReturnType<typeof userEvent.setup>) {
  await user.click(
    await screen.findByRole("button", { name: /Statistics 101/ }),
  );
  await user.click(
    await screen.findByRole("button", { name: /Statistics demo/ }),
  );
  await screen.findByRole("heading", { name: "Statistics demo" });
}

it("starts at courses, separates exams and assignments, and returns to courses", async () => {
  const user = userEvent.setup();
  const server = demoServer();
  render(<App />);
  await screen.findByRole("button", { name: /Statistics 101/ });
  expect(screen.queryByText("INSTRUCTOR WORKSPACE")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /Statistics demo/ }),
  ).not.toBeInTheDocument();
  expect(
    server.fetcher.mock.calls.some(([path]) =>
      String(path).includes("course_id="),
    ),
  ).toBe(false);
  await openAssessment(user);
  expect(screen.getByRole("navigation", { name: "Exams" })).toHaveTextContent(
    "Statistics demo",
  );
  expect(
    screen.getByRole("navigation", { name: "Assignments" }),
  ).not.toHaveTextContent("Statistics demo");
  expect(screen.getByLabelText("Rubric PDF")).toBeVisible();
  expect(
    screen.queryByLabelText("Handwritten paper PDF"),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /All courses/ }));
  expect(screen.getByRole("button", { name: /Statistics 101/ })).toBeVisible();
  expect(
    screen.queryByRole("navigation", { name: "Exams" }),
  ).not.toBeInTheDocument();
});

it("saves a rubric then grades a handwritten paper and preserves the results view", async () => {
  const user = userEvent.setup();
  const server = demoServer();
  render(<App />);
  await openAssessment(user);
  await user.upload(
    screen.getByLabelText("Rubric PDF"),
    new File(["scheme"], "rubric.pdf", { type: "application/pdf" }),
  );
  await user.click(
    screen.getByRole("button", { name: "Save rubric and continue" }),
  );
  await user.click(await screen.findByRole("radio", { name: /Handwritten/ }));
  await user.upload(
    screen.getByLabelText("Handwritten paper PDF"),
    new File(["paper"], "exam.pdf", { type: "application/pdf" }),
  );
  await user.click(screen.getByRole("button", { name: "Grade exam" }));
  expect(await screen.findByText("Q3 require rechecking.")).toBeInTheDocument();
  expect(screen.queryByText(/US\$/)).not.toBeInTheDocument();
  expect(
    server.fetcher.mock.calls.some(([p]) => String(p).includes("/resolve")),
  ).toBe(false);
});

it("shows actionable server errors", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            detail: "Local demo user is missing; run make seed",
          }),
          { status: 401 },
        ),
    ),
  );
  render(<App />);
  expect(await screen.findByRole("alert")).toHaveTextContent("run make seed");
});

it("opens backup tools and returns to the selected exam", async () => {
  const server = demoServer();
  server.detail.local_backup_supported = true;
  const original = server.fetcher.getMockImplementation()!;
  server.fetcher.mockImplementation(async (input, init) =>
    String(input) === "/api/v1/local-backups"
      ? new Response(
          JSON.stringify({ backups: [], copies: [], max_archive_bytes: 10000 }),
        )
      : original(input, init),
  );
  const user = userEvent.setup();
  render(<App />);
  await openAssessment(user);
  await user.click(screen.getByText("Workspace tools"));
  await user.click(screen.getByRole("button", { name: "Backups & recovery" }));
  await screen.findByRole("heading", { name: "Backups & recovery" });
  await user.click(screen.getByRole("button", { name: /Statistics demo/ }));
  await screen.findByRole("tab", { name: "Grade exam" });
});

it("saves explicit approval before enabling the approved CSV download", async () => {
  const user = userEvent.setup();
  const server = demoServer();
  server.detail.rubrics[0].state = "APPROVED";
  server.grades.status = "READY_FOR_APPROVAL";
  server.grades.total = "10.00";
  server.grades.questions.forEach((q) => {
    q.points = q.max_points;
    q.review = null;
    q.state = "VALIDATED";
  });
  server.detail.submissions = [server.grades];
  const download = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  const createURL = vi.fn(() => "blob:approved");
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = createURL;
      static revokeObjectURL = vi.fn();
    },
  );
  render(<App />);
  await openAssessment(user);
  await user.click(screen.getByRole("tab", { name: "Results" }));
  const csv = screen.getByRole("button", {
    name: "Download approved marks (CSV)",
  });
  expect(csv).toBeDisabled();
  await user.selectOptions(screen.getByLabelText("Submission"), "submission");
  await user.click(
    await screen.findByRole("button", { name: "Approve marks" }),
  );
  expect(
    await screen.findByText(
      "Marks approved. This paper is included in the CSV.",
    ),
  ).toBeVisible();
  expect(csv).toBeEnabled();
  await user.click(csv);
  expect(createURL).toHaveBeenCalledOnce();
  expect(download).toHaveBeenCalledOnce();
  expect(
    server.fetcher.mock.calls.some(([path]) =>
      String(path).endsWith("/approved-grades.csv"),
    ),
  ).toBe(true);
  expect(
    screen.queryByText("Proposed marks, cost and questions to recheck."),
  ).not.toBeInTheDocument();
  expect(screen.queryByText("EXAM")).not.toBeInTheDocument();
});
