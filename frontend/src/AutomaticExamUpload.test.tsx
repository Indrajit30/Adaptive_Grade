import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import AutomaticExamUpload from "./AutomaticExamUpload";
import { api } from "./api";
import type { AutomaticExam, Detail, PDFDocument, RubricImport } from "./api";

const detail = {
  id: "assignment",
  kind: "exam",
  max_points: "100",
  revision: 1,
  budget_limit_usd: "1",
  run_budget_limit_usd: "1",
  visual_grading_supported: true,
  rubrics: [],
} as unknown as Detail;
const job: AutomaticExam = {
  id: "job",
  document_id: "doc",
  pseudonym: "Paper 1",
  status: "READING",
  submission_id: null,
  run_id: null,
  error_code: null,
  spend_cap_usd: "0.5",
  known_cost_usd: "0.02",
  held_cost_usd: "0",
};
afterEach(() => vi.restoreAllMocks());
const perform = async (task: () => Promise<void>) => task();

it("saves marks and rubric before exposing paper input, then routes handwritten PDF", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method) => {
      if (path.endsWith("/automatic-exams") && !method) return [];
      if (path === "/assignments/assignment" && method === "PATCH")
        return { revision: 2 };
      if (path.endsWith("/use-uploaded-rubric")) return {};
      if (path === "/documents/doc/automatic-exams") return job;
      throw new Error("Unexpected route");
    });
  const rubric = vi
    .spyOn(api, "uploadRubric")
    .mockResolvedValue({ id: "scheme" } as RubricImport);
  const exam = vi
    .spyOn(api, "uploadDocument")
    .mockResolvedValue({ id: "doc" } as PDFDocument);
  render(
    <AutomaticExamUpload
      detail={detail}
      busy={false}
      perform={perform}
      refresh={async () => {}}
      showGrades={async () => {}}
    />,
  );
  expect(
    screen.queryByRole("radio", { name: /Handwritten/ }),
  ).not.toBeInTheDocument();
  await user.type(screen.getByLabelText("Total marks"), "100");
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
    new File(["scan"], "exam.pdf", { type: "application/pdf" }),
  );
  await user.click(screen.getByRole("button", { name: "Grade exam" }));
  await screen.findByText("Reading the paper");
  expect(rubric).toHaveBeenCalledOnce();
  expect(exam).toHaveBeenCalledOnce();
  expect(json).toHaveBeenCalledWith(
    "/assignments/assignment/use-uploaded-rubric",
    "POST",
    { import_id: "scheme", expected_max_points: "100" },
  );
  expect(json).toHaveBeenCalledWith(
    "/documents/doc/automatic-exams",
    "POST",
    expect.objectContaining({
      grading_strategy: "ocr_assisted_visual",
      pseudonym: "exam.pdf",
      spend_cap_usd: "0.5",
    }),
  );
});

it("offers pasted typed answers and sends a text source without handwriting processing", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method) =>
      path.endsWith("automatic-exams") && method ? job : [],
    );
  const upload = vi
    .spyOn(api, "uploadDocument")
    .mockResolvedValue({ id: "doc" } as PDFDocument);
  render(
    <AutomaticExamUpload
      detail={{
        ...detail,
        rubrics: [{ state: "APPROVED" }] as Detail["rubrics"],
      }}
      busy={false}
      perform={perform}
      refresh={async () => {}}
      showGrades={async () => {}}
    />,
  );
  await user.click(screen.getByRole("radio", { name: /Typed text/ }));
  expect(screen.getByLabelText("Typed paper PDF")).toHaveAttribute(
    "accept",
    ".pdf,application/pdf",
  );
  await user.click(screen.getByRole("radio", { name: "Paste answers" }));
  await user.type(screen.getByLabelText("Student’s answers"), "Q1\nMy answer");
  await user.click(screen.getByRole("button", { name: "Grade exam" }));
  await waitFor(() => expect(upload).toHaveBeenCalledOnce());
  expect(upload.mock.calls[0][1].type).toBe("text/plain");
  expect(json).toHaveBeenCalledWith(
    "/documents/doc/automatic-exams",
    "POST",
    expect.objectContaining({
      grading_strategy: "text_only",
      model_profile: "typed-economy",
    }),
  );
});

it("uploads pasted rubric as text with the declared marks", async () => {
  const user = userEvent.setup();
  vi.spyOn(api, "json").mockImplementation(async (_, method) =>
    method === "PATCH" ? { revision: 2 } : [],
  );
  const upload = vi
    .spyOn(api, "uploadRubric")
    .mockResolvedValue({ id: "scheme" } as RubricImport);
  render(
    <AutomaticExamUpload
      detail={detail}
      busy={false}
      perform={perform}
      refresh={async () => {}}
      showGrades={async () => {}}
    />,
  );
  await user.type(screen.getByLabelText("Total marks"), "4");
  await user.click(screen.getByRole("radio", { name: /Paste rubric/ }));
  await user.type(
    screen.getByLabelText("Rubric text"),
    "Q1 (4 marks): Correct answer",
  );
  await user.click(
    screen.getByRole("button", { name: "Save rubric and continue" }),
  );
  await screen.findByText("Rubric ready");
  expect(upload.mock.calls[0][1].type).toBe("text/plain");
});

it("restores results and cost without making another paid request", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockResolvedValue([
      { ...job, status: "REVIEW_REQUIRED", submission_id: "paper" },
    ]);
  const show = vi.fn(async () => {});
  render(
    <AutomaticExamUpload
      detail={detail}
      busy={false}
      perform={perform}
      refresh={async () => {}}
      showGrades={show}
    />,
  );
  await user.click(await screen.findByRole("button", { name: "Review" }));
  expect(show).toHaveBeenCalledWith("paper");
  expect(
    json.mock.calls.every(([, method]) => !method || method === "GET"),
  ).toBe(true);
  expect(screen.queryByText(/AI cost so far/)).not.toBeInTheDocument();
  expect(screen.getByText("Paper 1").closest("article")).toHaveClass(
    "automatic-exam-row--help",
  );
});

it("reuses a saved rubric and paper without another upload or intermediate checks", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path) =>
      path.includes("/assignments/")
        ? []
        : path === "/documents/doc"
          ? { id: "doc" }
          : job,
    );
  const upload = vi.spyOn(api, "uploadDocument");
  render(
    <AutomaticExamUpload
      detail={{
        ...detail,
        rubrics: [{ state: "APPROVED" }] as Detail["rubrics"],
      }}
      preparedDocument={{ id: "doc", pseudonym: "Saved paper" }}
      busy={false}
      perform={perform}
      refresh={async () => {}}
      showGrades={async () => {}}
    />,
  );
  await user.click(screen.getByRole("button", { name: "Grade exam" }));
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/documents/doc/automatic-exams",
      "POST",
      expect.objectContaining({ pseudonym: "Saved paper" }),
    ),
  );
  expect(upload).not.toHaveBeenCalled();
});

it("lets the instructor select Lenient and pins the mode and ordered pages on the new job", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method) =>
      path.includes("/assignments/")
        ? []
        : path === "/documents/doc"
          ? { id: "doc" }
          : method === "POST"
            ? job
            : [],
    );
  render(
    <AutomaticExamUpload
      detail={{
        ...detail,
        rubrics: [{ state: "APPROVED" }] as Detail["rubrics"],
      }}
      preparedDocument={{ id: "doc", pseudonym: "Retest" }}
      busy={false}
      perform={perform}
      refresh={async () => {}}
      showGrades={async () => {}}
    />,
  );
  expect(screen.getByRole("radio", { name: /^Normal/ })).toBeChecked();
  await user.click(screen.getByRole("radio", { name: /^Lenient/ }));
  await user.click(screen.getByRole("button", { name: "Grade exam" }));
  await waitFor(() =>
    expect(json).toHaveBeenCalledWith(
      "/documents/doc/automatic-exams",
      "POST",
      expect.objectContaining({
        grading_style: "lenient",
        ordered_pages: true,
      }),
    ),
  );
});

it("shows saved marks and renames a paper without grading again", async () => {
  const user = userEvent.setup();
  let saved = {
    ...job,
    status: "READY_FOR_APPROVAL",
    submission_id: "paper",
    total: "93.00",
    max_points: "100",
    label_revision: 0,
  };
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method, body) => {
      if (!method) return [saved];
      if (method === "PATCH" && path === "/automatic-exams/job/label") {
        expect(body).toEqual({ name: "Student A", expected_revision: 0 });
        saved = { ...saved, pseudonym: "Student A", label_revision: 1 };
        return saved;
      }
      throw new Error("Unexpected request");
    });
  const refresh = vi.fn(async () => {});
  render(
    <AutomaticExamUpload
      detail={detail}
      busy={false}
      perform={perform}
      refresh={refresh}
      showGrades={async () => {}}
    />,
  );
  expect(await screen.findByText(/93 \/ 100/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Rename Paper 1" }));
  const name = screen.getByRole("textbox", { name: "Paper name" });
  await user.clear(name);
  await user.type(name, "Student A");
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(
    await screen.findByRole("heading", { name: "Student A" }),
  ).toBeVisible();
  expect(refresh).toHaveBeenCalledOnce();
  expect(
    json.mock.calls.filter(([, method]) => method && method !== "GET"),
  ).toHaveLength(1);
});

it("labels incomplete marks and permits cancelling a rename without a write", async () => {
  vi.spyOn(api, "json").mockResolvedValue([
    {
      ...job,
      status: "REVIEW_REQUIRED",
      provisional_points: "12.5",
      max_points: "20",
      total: null,
    },
  ]);
  const user = userEvent.setup();
  render(
    <AutomaticExamUpload
      detail={detail}
      busy={false}
      perform={perform}
      refresh={async () => {}}
      showGrades={async () => {}}
    />,
  );
  expect(await screen.findByText(/12.5 marks so far/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Rename Paper 1" }));
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("heading", { name: "Paper 1" })).toBeVisible();
  expect(
    vi
      .mocked(api.json)
      .mock.calls.every(([, method]) => !method || method === "GET"),
  ).toBe(true);
});

it("queues multiple PDFs separately with filename labels and no visible prices", async () => {
  const user = userEvent.setup();
  const json = vi
    .spyOn(api, "json")
    .mockImplementation(async (path, method, body) =>
      method
        ? {
            ...job,
            id: (body as { pseudonym: string }).pseudonym,
            pseudonym: (body as { pseudonym: string }).pseudonym,
          }
        : [],
    );
  const upload = vi
    .spyOn(api, "uploadDocument")
    .mockImplementation(
      async (_path, file) => ({ id: file.name }) as PDFDocument,
    );
  render(
    <AutomaticExamUpload
      detail={{
        ...detail,
        rubrics: [{ state: "APPROVED" }] as Detail["rubrics"],
      }}
      busy={false}
      perform={perform}
      refresh={async () => {}}
      showGrades={async () => {}}
    />,
  );
  await user.click(screen.getByRole("radio", { name: /Typed text/ }));
  await user.upload(screen.getByLabelText("Typed paper PDF"), [
    new File(["one"], "Alice.pdf", { type: "application/pdf" }),
    new File(["two"], "Bob.pdf", { type: "application/pdf" }),
  ]);
  expect(screen.getByText("0 of 2 papers queued")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Grade 2 papers" }));
  await waitFor(() => expect(upload).toHaveBeenCalledTimes(2));
  await screen.findByRole("heading", { name: "Bob.pdf" });
  expect(json).toHaveBeenCalledWith(
    "/documents/Alice.pdf/automatic-exams",
    "POST",
    expect.objectContaining({
      pseudonym: "Alice.pdf",
      model_profile: "typed-economy",
      ordered_pages: true,
    }),
  );
  expect(json).toHaveBeenCalledWith(
    "/documents/Bob.pdf/automatic-exams",
    "POST",
    expect.objectContaining({
      pseudonym: "Bob.pdf",
      model_profile: "typed-economy",
    }),
  );
  expect(
    screen.queryByText(/Maximum AI cost|US\$|spending limit/),
  ).not.toBeInTheDocument();
});
