import { useEffect, useState } from "react";
import { api, key, readable } from "./api";
import type {
  Rubric,
  RubricImport,
  SourceReference,
  RubricAIRequest,
} from "./api";
import RubricAIControls from "./RubricAIControls";
import PDFSource from "./PDFSource";

export default function RubricPDFImport({
  assignmentId,
  sourceId,
  aiRequestId,
  assignmentBudget,
  assignmentMax,
  busy,
  perform,
  onDraft,
  expanded = false,
}: {
  expanded?: boolean;
  assignmentId: string;
  sourceId?: string;
  aiRequestId?: string | null;
  assignmentBudget: string;
  assignmentMax: string;
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  onDraft: (rubric: Rubric) => void;
}) {
  const [document, setDocument] = useState<RubricImport | null>(null);
  const [previous, setPrevious] = useState<
    { id: string; page_count: number }[]
  >([]);
  const [selectedAI, setSelectedAI] = useState<RubricAIRequest | null>(null);
  const [pastedText, setPastedText] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setDocument(null);
    setSelectedAI(null);
    setPrevious([]);
    setError("");
    void api
      .json<{ id: string; page_count: number }[]>(
        `/assignments/${assignmentId}/rubric-imports`,
      )
      .then((rows) => {
        if (active) setPrevious(rows);
      })
      .catch((e: Error) => {
        if (active) setError(e.message);
      });
    if (sourceId)
      void api
        .json<RubricImport>(`/rubric-imports/${sourceId}`)
        .then((value) => {
          if (active) setDocument(value);
        })
        .catch((e: Error) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [assignmentId, sourceId]);
  useEffect(() => {
    setSelectedAI(null);
  }, [document?.id]);
  const proposal = document?.current_proposal ?? document?.proposal;
  const marks = (value: string) =>
    Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 });
  const totalMismatch =
    !!proposal?.rubric &&
    Number(proposal.rubric.max_points) !== Number(assignmentMax);
  const openDraft = () => {
    if (!document || !proposal) return;
    const draft: Rubric = structuredClone(
      proposal.rubric ?? {
        max_points: "0",
        questions: [],
        unresolved_flags: ["SOURCE_REVIEW_REQUIRED"],
      },
    );
    draft.source = {
      document_id: document.id,
      sha256: document.sha256,
      reviewed: false,
      references: proposal.rubric ? proposal.references : [],
    };
    onDraft(draft);
  };
  const references: SourceReference[] = document
    ? (selectedAI?.proposal?.references ?? proposal?.references ?? []).flatMap(
        (ref) => {
          const page = document.extraction.pages.find(
            (p) => p.number === ref.page,
          );
          return (page?.lines ?? [])
            .filter((line) => line.start < ref.end && line.end > ref.start)
            .map((line) => ({
              page: ref.page,
              text_start: line.start,
              text_end: line.end,
              bbox: line.bbox as [number, number, number, number],
              excerpt: line.text,
            }));
        },
      )
    : [];
  return (
    <details open={expanded || !!sourceId} className="rubric-pdf-import">
      <summary>Professor’s marking scheme</summary>
      <div className="rubric-import-content">
        <p>
          Upload or paste the professor’s marking scheme. Check the suggested
          distribution before confirming it. If some marks are unclear, you can
          correct them in the draft.
        </p>
        <label>
          Rubric PDF or text file
          <input
            type="file"
            accept=".pdf,.txt,application/pdf,text/plain"
            disabled={busy}
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file)
                void perform(async () => {
                  const result = await api.uploadRubric(
                    `/assignments/${assignmentId}/rubric-imports`,
                    file,
                    key(),
                  );
                  setDocument(result);
                  setSelectedAI(null);
                  setPrevious((rows) => [
                    {
                      id: result.id,
                      page_count: result.extraction.pages.length,
                    },
                    ...rows.filter((r) => r.id !== result.id),
                  ]);
                });
              e.target.value = "";
            }}
          />
        </label>
        <details>
          <summary>Paste rubric text instead</summary>
          <label>
            Professor’s rubric text
            <textarea
              rows={6}
              value={pastedText}
              disabled={busy}
              onChange={(e) => setPastedText(e.target.value)}
            />
          </label>
          <button
            disabled={busy || !pastedText.trim()}
            onClick={() =>
              void perform(async () => {
                const value = await api.uploadRubric(
                  `/assignments/${assignmentId}/rubric-imports`,
                  new File([pastedText], "marking-scheme.txt", {
                    type: "text/plain",
                  }),
                  key(),
                );
                setDocument(value);
                setSelectedAI(null);
                setPrevious((rows) => [
                  { id: value.id, page_count: value.extraction.pages.length },
                  ...rows.filter((r) => r.id !== value.id),
                ]);
              })
            }
          >
            Read marking scheme
          </button>
        </details>
        {!!previous.length && (
          <label>
            Previously uploaded marking scheme
            <select
              value={document?.id ?? ""}
              disabled={busy}
              onChange={(e) => {
                const id = e.target.value;
                if (id)
                  void perform(async () =>
                    setDocument(
                      await api.json<RubricImport>(`/rubric-imports/${id}`),
                    ),
                  );
              }}
            >
              <option value="">Choose an upload</option>
              {previous.map((row, index) => (
                <option key={row.id} value={row.id}>
                  Upload {previous.length - index} · {row.page_count} pages
                </option>
              ))}
            </select>
          </label>
        )}
        {error && <p role="alert">{error}</p>}
        {document && proposal && (
          <>
            <div role="status" className="rubric-import-distribution">
              {proposal.rubric ? (
                <>
                  <h3>Suggested mark distribution</h3>
                  <p>
                    Found {proposal.rubric.questions.length}{" "}
                    {proposal.rubric.questions.length === 1
                      ? "question"
                      : "questions"}{" "}
                    totalling {marks(proposal.rubric.max_points)} marks. This
                    assignment is worth {marks(assignmentMax)} marks.
                  </p>
                  {totalMismatch && (
                    <p
                      role="alert"
                      className="alert warning rubric-total-warning"
                    >
                      The totals don’t match. Check that you selected the
                      correct assignment and marking scheme, or correct the
                      marks in the draft before confirming.
                    </p>
                  )}
                  <table aria-label="Suggested mark distribution">
                    <thead>
                      <tr>
                        <th>Question</th>
                        <th>Parts</th>
                        <th>Marks</th>
                      </tr>
                    </thead>
                    <tbody>
                      {proposal.rubric.questions.map((question) => (
                        <tr key={question.id}>
                          <td>{question.id}</td>
                          <td>{question.criteria.length}</td>
                          <td>{marks(question.max_points)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </>
              ) : (
                <p>
                  Your file was uploaded, but a complete mark distribution could
                  not be read. Check the notes below and enter the missing marks
                  in a manual draft. No questions have been imported yet.
                </p>
              )}
            </div>
            {document.current_proposal && (
              <p className="fine-print">
                Updated reading of this saved upload. Existing rubric versions
                stay unchanged.
              </p>
            )}
            <div className="rubric-import-actions">
              <button disabled={busy} onClick={openDraft}>
                {proposal.rubric
                  ? "Review and edit rubric"
                  : "Start a manual draft from this PDF"}
              </button>
              <p className="fine-print">
                {proposal.rubric
                  ? "Copies the detected questions, answers and marks into an editable, unsaved rubric."
                  : "Opens an empty rubric linked to your uploaded marking scheme."}{" "}
                Review it, save the draft, then confirm the mark distribution
                before grading.
              </p>
            </div>
            {sourceId && document.id !== sourceId && (
              <p className="alert">
                Previewing another upload. The current draft still uses its
                linked original.{" "}
                <button
                  className="text-button"
                  disabled={busy}
                  onClick={() =>
                    void perform(async () =>
                      setDocument(
                        await api.json<RubricImport>(
                          `/rubric-imports/${sourceId}`,
                        ),
                      ),
                    )
                  }
                >
                  Return to draft source
                </button>
              </p>
            )}
            <div className="rubric-import-preview">
              <PDFSource
                documentId={document.id}
                sourceKind={
                  document.source_mime === "text/plain" ? "text" : "pdf"
                }
                pageCount={document.extraction.pages.length}
                references={references}
                sourcePath={`/rubric-imports/${document.id}`}
              />
              <div className="rubric-import-notes">
                <details>
                  <summary>Assisted reading options</summary>
                  <RubricAIControls
                    document={document}
                    linkedRequestId={
                      document.id === sourceId ? aiRequestId : undefined
                    }
                    assignmentCap={assignmentBudget}
                    busy={busy}
                    perform={perform}
                    onDraft={onDraft}
                    onSelect={setSelectedAI}
                  />
                </details>
                {[
                  ...new Set(
                    [
                      ...document.extraction.flags,
                      ...document.extraction.pages.flatMap((p) => p.flags),
                      ...proposal.flags,
                    ].filter((flag) => flag !== "ASSIGNMENT_TOTAL_MISMATCH"),
                  ),
                ].map((flag) => (
                  <p className="alert" key={flag}>
                    {flag.includes("CRITERION_TOTAL_MISMATCH")
                      ? `${flag.split(":")[0]}: the marks do not add up. Check this question’s distribution in your draft.`
                      : readable(flag)}
                  </p>
                ))}
                {document.extraction.pages.map((page) => (
                  <details key={page.number}>
                    <summary>Extracted text · page {page.number}</summary>
                    <pre
                      style={{
                        whiteSpace: "pre-wrap",
                        overflowWrap: "anywhere",
                      }}
                    >
                      {page.text ||
                        "No extractable text. Inspect the original page."}
                    </pre>
                  </details>
                ))}
                <ul>
                  {proposal.review_notes.map((note) => (
                    <li key={note}>{note}</li>
                  ))}
                </ul>
              </div>
            </div>
          </>
        )}
      </div>
    </details>
  );
}
