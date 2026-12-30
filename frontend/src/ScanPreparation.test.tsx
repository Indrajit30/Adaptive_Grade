import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import ScanPreparation from "./ScanPreparation";
import PDFSource from "./PDFSource";
import { api } from "./api";
import type { PDFDocument, OriginalReference } from "./api";

afterEach(() => vi.restoreAllMocks());
const doc = (id: string): PDFDocument => ({
  id,
  revision: 1,
  state: "MAPPING_REQUIRED",
  sha256: "a".repeat(64),
  rubric_version_id: "rubric",
  questions: [],
  suggested_answers: [],
  mapping_flags: [],
  submission_id: null,
  extraction: {
    flags: [],
    pages: [
      {
        number: 1,
        width: 300,
        height: 200,
        text: "",
        lines: [],
        rotation: 0,
        flags: [],
      },
    ],
  },
});

it("keeps each photo linked to its source when ordering a combined paper", async () => {
  const prepared = doc("prepared");
  const json = vi.spyOn(api, "json").mockResolvedValue(prepared);
  const onPrepared = vi.fn();
  const user = userEvent.setup();
  const documents = [doc("photo-a"), doc("photo-b")];
  render(
    <ScanPreparation
      assignmentId="assignment"
      documents={documents}
      pending={[]}
      busy={false}
      perform={async (task) => {
        await task();
      }}
      onPrepared={onPrepared}
      onAdd={vi.fn()}
    />,
  );
  await user.selectOptions(screen.getByLabelText("Page 2 rotation"), "270");
  await user.click(screen.getByRole("button", { name: "Move page 2 up" }));
  expect(screen.getByAltText("Layout page 1")).toHaveAttribute(
    "src",
    "/api/v1/documents/photo-b/pages/1/preview",
  );
  await user.click(
    screen.getByRole("button", {
      name: "Apply layout and start fresh mapping",
    }),
  );
  expect(json).toHaveBeenCalledWith(
    "/assignments/assignment/prepared-documents",
    "POST",
    {
      idempotency_key: expect.any(String),
      pages: [
        { document_id: "photo-b", page: 1, rotation: 270 },
        { document_id: "photo-a", page: 1, rotation: 0 },
      ],
    },
  );
  expect(onPrepared).toHaveBeenCalledWith(prepared);
});

it("shows inverse-mapped original evidence while keeping the prepared highlight", async () => {
  const origin: OriginalReference = {
    document_id: "photo-a",
    page: 1,
    rotation: 90,
    file_id: "file",
    sha256: "a".repeat(64),
    mime: "image/png",
    bbox: [0.1, 0.1, 0.6, 0.4],
    excerpt: "Visible work",
  };
  const user = userEvent.setup();
  render(
    <PDFSource
      documentId="prepared"
      preparation={{ pages: [origin] }}
      references={[
        {
          page: 1,
          text_start: 0,
          text_end: 0,
          bbox: [0.6, 0.1, 0.9, 0.6],
          excerpt: "Visible work",
        },
      ]}
      originalReferences={[origin]}
    />,
  );
  await user.click(
    screen.getByRole("checkbox", { name: "Compare unchanged original" }),
  );
  expect(screen.getByAltText("Original image page 1")).toHaveAttribute(
    "src",
    "/api/v1/documents/photo-a/pages/1/preview",
  );
  const highlights =
    document.querySelectorAll<HTMLElement>(".source-highlight");
  expect(highlights).toHaveLength(2);
  expect(highlights[0].style.left).toBe("60%");
  expect(highlights[1].style.left).toBe("10%");
});
