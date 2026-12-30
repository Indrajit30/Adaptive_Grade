import { useEffect, useRef, useState } from "react";
import { api, key, readable, DOCX_MIME } from "./api";
import type {
  MappedAnswer,
  PDFDocument,
  SourceRange,
  Status,
  BoundingBox,
  ConfirmedTranscription,
  TranscriptionRequest,
} from "./api";
import HandwritingPanel from "./HandwritingPanel";
import PDFSource from "./PDFSource";
import ScanPreparation from "./ScanPreparation";
import AutomaticReading from "./AutomaticReading";

interface Props {
  assignmentId: string;
  initialDocumentId?: string;
  initialPseudonym?: string;
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  refresh: () => Promise<void>;
}

const excerpt = (document: PDFDocument, range: SourceRange) =>
  Array.from(
    document.extraction.pages.find((p) => p.number === range.page)?.text ?? "",
  )
    .slice(range.start, range.end)
    .join("");

export default function PDFSubmission({
  assignmentId,
  initialDocumentId,
  initialPseudonym,
  busy,
  perform,
  refresh,
}: Props) {
  const [files, setFiles] = useState<File[]>([]);
  const uploaded = useRef<Record<number, PDFDocument>>({});
  const [sources, setSources] = useState<PDFDocument[]>([]);
  const [token, setToken] = useState(key);
  const [document, setDocument] = useState<PDFDocument | null>(null);
  const [pending, setPending] = useState<
    {
      id: string;
      page_count: number;
      saved_readings?: number;
      created_at?: string;
    }[]
  >([]);
  const [answers, setAnswers] = useState<MappedAnswer[]>([]);
  const [pageNumber, setPageNumber] = useState(1);
  const [selection, setSelection] = useState<SourceRange | null>(null);
  const [region, setRegion] = useState<BoundingBox | null>(null);
  const [transcriptions, setTranscriptions] = useState<
    Record<string, ConfirmedTranscription>
  >({});
  const [target, setTarget] = useState("");
  const [pageReviews, setPageReviews] = useState<Record<number, string>>({});
  const [pseudonym, setPseudonym] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [submissionKey, setSubmissionKey] = useState(key);
  const [reviewRequest, setReviewRequest] =
    useState<TranscriptionRequest | null>(null);
  const [reviewSequence, setReviewSequence] = useState(0);
  const reviewPanel = useRef<HTMLDivElement>(null);
  const answerList = useRef<HTMLDivElement>(null);
  const sourcePanel = useRef<HTMLDivElement>(null);
  const [manualOpen, setManualOpen] = useState(false);
  useEffect(() => {
    void perform(async () => {
      setPending(await api.json(`/assignments/${assignmentId}/documents`));
    });
  }, [assignmentId, perform]);

  const load = (value: PDFDocument) => {
    setDocument(value);
    setSources([value]);
    const saved = value.checked_readings ?? [];
    setAnswers(
      structuredClone(value.suggested_answers).map((answer) => {
        const rows = saved.filter(
          (row) => row.question_id === answer.question_id,
        );
        if (!rows.length) return answer;
        const uncertain = rows.some((row) =>
          ["ambiguous", "illegible", "crossed_out"].includes(row.status),
        );
        return {
          ...answer,
          transcription_ids: rows.map((row) => row.id),
          status: uncertain
            ? ("ambiguous" as Status)
            : rows.some((row) => row.status === "answered")
              ? ("answered" as Status)
              : answer.ranges.length
                ? answer.status
                : ("blank" as Status),
        };
      }),
    );
    setPageNumber(1);
    setRegion(null);
    setTranscriptions(Object.fromEntries(saved.map((row) => [row.id, row])));
    setSelection(null);
    setTarget(value.questions[0]?.id ?? "");
    setPageReviews({});
    setConfirmed(false);
    setSubmissionKey(key());
    setReviewRequest(null);
    setManualOpen(false);
  };
  useEffect(() => {
    if (!initialDocumentId) return;
    let active = true;
    void perform(async () => {
      const result = await api.json<PDFDocument>(
        `/documents/${initialDocumentId}`,
      );
      if (active) {
        load(result);
        setPseudonym(initialPseudonym ?? "");
      }
    });
    return () => {
      active = false;
    };
  }, [initialDocumentId, initialPseudonym, perform]);

  const page = document?.extraction.pages.find((p) => p.number === pageNumber);
  const edit = (id: string, patch: Partial<MappedAnswer>) => {
    setAnswers((rows) =>
      rows.map((row) => (row.question_id === id ? { ...row, ...patch } : row)),
    );
    setConfirmed(false);
    setSubmissionKey(key());
  };
  const assign = (append: boolean) => {
    if (!selection || !target) return;
    const prior = answers.find((a) => a.question_id === target)!;
    edit(target, {
      status: "answered",
      ranges: append ? [...prior.ranges, selection] : [selection],
    });
  };
  const attach = (row: ConfirmedTranscription) => {
    setTranscriptions((rows) => ({ ...rows, [row.id]: row }));
    setDocument((current) =>
      current?.id === row.document_id
        ? {
            ...current,
            checked_readings: [
              ...(current.checked_readings ?? []).filter(
                (r) => r.id !== row.id,
              ),
              row,
            ],
          }
        : current,
    );
    const prior = answers.find((a) => a.question_id === row.question_id)!;
    const uncertain = ["ambiguous", "illegible", "crossed_out"];
    let status = row.status;
    const priorHasWork = prior.ranges.length || prior.transcription_ids?.length;
    if (
      !uncertain.includes(row.status) &&
      uncertain.includes(prior.status) &&
      priorHasWork
    )
      status = prior.status;
    if (row.status === "blank" && prior.status === "answered")
      status = "answered";
    edit(row.question_id, {
      status,
      transcription_ids: [
        ...new Set([...(prior.transcription_ids ?? []), row.id]),
      ],
    });
  };
  const isChecked = (request: TranscriptionRequest) =>
    Object.values(transcriptions).some(
      (row) =>
        row.ai_request_id === request.id ||
        (row.question_id === request.question_id &&
          row.page === request.page &&
          row.bbox.join(",") === request.bbox.join(",")),
    );
  const unreadSavedParts = (answer: MappedAnswer) =>
    (document?.identical_read_upload?.additional_answers ?? []).filter(
      (part) =>
        part.question_id === answer.question_id &&
        !(answer.transcription_ids ?? []).some(
          (id) => transcriptions[id]?.page === part.page,
        ) &&
        !answer.ranges.some(
          (range) => range.page === part.page && range.end > range.start,
        ),
    );
  const answerReviewState = (
    answer: MappedAnswer,
  ): "checked" | "review" | "help" => {
    const drafts = (document?.reading_suggestions ?? []).filter(
      (r) => r.question_id === answer.question_id,
    );
    const hasCheckedAnswer = !!answer.transcription_ids?.length;
    if (unreadSavedParts(answer).length) return "help";
    if (
      hasCheckedAnswer &&
      drafts.every(isChecked) &&
      !["ambiguous", "illegible", "crossed_out"].includes(answer.status)
    )
      return "checked";
    return hasCheckedAnswer ||
      drafts.length > 0 ||
      answer.ranges.some((r) => r.end > r.start)
      ? "review"
      : "help";
  };
  const reviewLabels = {
    checked: "Checked",
    review: "Needs checking",
    help: "Not read",
  };
  const reviewReading = (request: TranscriptionRequest) => {
    setPageNumber(request.page);
    setRegion(request.bbox);
    setTarget(request.question_id);
    setReviewRequest(request);
    setReviewSequence((value) => value + 1);
    requestAnimationFrame(() =>
      reviewPanel.current?.scrollIntoView?.({
        block: "start",
        behavior: "smooth",
      }),
    );
  };
  const updateProposal = (request: TranscriptionRequest) => {
    setDocument((current) =>
      current?.id === request.document_id
        ? {
            ...current,
            reading_suggestions: request.proposal
              ? [
                  request,
                  ...(current.reading_suggestions ?? []).filter(
                    (r) =>
                      r.id !== request.id &&
                      !(
                        r.question_id === request.question_id &&
                        r.page === request.page &&
                        r.bbox.join(",") === request.bbox.join(",")
                      ),
                  ),
                ]
              : current.reading_suggestions,
          }
        : current,
    );
  };
  const showPage = (number: number, question?: string) => {
    setPageNumber(number);
    setSelection(null);
    setRegion(null);
    setReviewRequest(null);
    if (question) {
      setTarget(question);
      setManualOpen(true);
    }
    requestAnimationFrame(() =>
      sourcePanel.current?.scrollIntoView?.({
        block: "start",
        behavior: "smooth",
      }),
    );
  };
  const openSavedReadings = () =>
    void perform(async () => {
      if (document?.identical_read_upload)
        load(
          await api.json<PDFDocument>(
            `/documents/${document.identical_read_upload.document_id}`,
          ),
        );
    });
  const pages = document?.extraction.pages ?? [];
  const unreviewedPages = pages.filter((page) => !pageReviews[page.number]);
  const pagesNeedingAttention = pages.filter(
    (page) => pageReviews[page.number] === "needs_review",
  );
  const submissionRequirements = [
    ...(!pseudonym.trim() ? ["Enter a student label below."] : []),
    ...(unreviewedPages.length
      ? [
          `Record a review for ${unreviewedPages.length} remaining page${unreviewedPages.length === 1 ? "" : "s"}.`,
        ]
      : []),
    ...(!confirmed
      ? ["Tick the final confirmation after checking the paper."]
      : []),
  ];
  const unsavedReadings = (document?.reading_suggestions ?? []).filter(
    (request) =>
      answers.find((answer) => answer.question_id === request.question_id)
        ?.status !== "missing" &&
      !answers
        .find((answer) => answer.question_id === request.question_id)
        ?.transcription_ids?.some((id) => {
          const checked = transcriptions[id];
          return (
            checked &&
            (checked.ai_request_id === request.id ||
              (checked.question_id === request.question_id &&
                checked.page === request.page &&
                checked.bbox.join(",") === request.bbox.join(",")))
          );
        }),
  );
  if (unsavedReadings.length)
    submissionRequirements.push(
      `Check and save ${unsavedReadings.length} draft answer${unsavedReadings.length === 1 ? "" : "s"} so their text is included.`,
    );
  return (
    <section className="pdf-intake card">
      <h3>Upload a PDF, image or DOCX</h3>
      <p className="muted">
        Upload one student’s paper, check the answers, then send it for grading.
      </p>
      <div className="row wrap">
        <label>
          Submission file
          <input
            type="file"
            multiple
            accept={`.pdf,.jpg,.jpeg,.png,.docx,application/pdf,image/jpeg,image/png,${DOCX_MIME}`}
            disabled={busy}
            onChange={(e) => {
              setFiles(Array.from(e.target.files ?? []));
              uploaded.current = {};
              setSources([]);
              setToken(key());
              setDocument(null);
            }}
          />
        </label>
        <button
          disabled={busy || !files.length}
          onClick={() =>
            void perform(async () => {
              if (files.length > 100)
                throw new Error("Select at most 100 files for one paper");
              if (
                files.length > 1 &&
                files.some(
                  (f) => f.type === DOCX_MIME || /\.docx$/i.test(f.name),
                )
              )
                throw new Error(
                  "Upload one DOCX at a time; use PDF/images to combine pages",
                );
              const values: PDFDocument[] = [];
              for (let i = 0; i < files.length; i++) {
                const value =
                  uploaded.current[i] ??
                  (await api.uploadDocument(
                    `/assignments/${assignmentId}/documents`,
                    files[i],
                    `${token}:${i}`,
                  ));
                uploaded.current[i] = value;
                values.push(value);
                setPending((rows) =>
                  rows.some((p) => p.id === value.id)
                    ? rows
                    : [
                        ...rows,
                        {
                          id: value.id,
                          page_count: value.extraction.pages.length,
                        },
                      ],
                );
              }
              if (values.length === 1) load(values[0]);
              else {
                setDocument(null);
                setSources(values);
              }
            })
          }
        >
          Upload and extract
        </button>
      </div>
      <p className="fine-print">
        Select multiple photos to build one student’s paper. Use Multiple PDFs
        for separate students.
      </p>
      {sources.length > 0 &&
        sources.every(
          (s) => s.state !== "CONFIRMED" && s.source_mime !== DOCX_MIME,
        ) && (
          <details className="preparation-options" open={sources.length > 1}>
            <summary>Rotate or reorder pages (optional)</summary>
            <ScanPreparation
              assignmentId={assignmentId}
              documents={sources}
              pending={pending}
              busy={busy}
              perform={perform}
              onPrepared={(value) => {
                load(value);
                setPending((rows) => [
                  { id: value.id, page_count: value.extraction.pages.length },
                  ...rows.filter((p) => p.id !== value.id),
                ]);
              }}
              onAdd={(value) => {
                setSources((rows) => [...rows, value]);
                setDocument(null);
              }}
            />
          </details>
        )}
      {pending.length > 0 && (
        <label className="resume-pdf">
          Continue a saved paper
          <select
            value={
              pending.some((row) => row.id === document?.id) ? document!.id : ""
            }
            disabled={busy}
            onChange={(e) => {
              if (e.target.value)
                void perform(async () =>
                  load(await api.json(`/documents/${e.target.value}`)),
                );
            }}
          >
            <option value="">Choose a paper to review</option>
            {pending.map((p, index) => (
              <option key={p.id} value={p.id}>
                {p.created_at
                  ? `Saved ${new Date(p.created_at).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}`
                  : `Paper ${index + 1}`}{" "}
                · {p.page_count} pages
                {p.saved_readings ? " · Answers available" : ""}
              </option>
            ))}
          </select>
        </label>
      )}
      {document && document.state === "CONFIRMED" && (
        <div className="alert success" role="status">
          Paper added. It is ready for grading in the list below.
        </div>
      )}
      {document && document.state !== "CONFIRMED" && (
        <>
          {document.answer_revision_of && (
            <div className="saved-reading-recovery" role="status">
              <span className="review-badge review-badge--working">
                Editable answer copy
              </span>
              <h4>Saved readings loaded — check them before grading</h4>
              <p>
                No new AI reading charge. Check and save the answers, then add
                this corrected copy for grading. The previous submission and
                marks stay unchanged.
              </p>
            </div>
          )}
          {document.vision_enabled &&
            document.source_mime !== DOCX_MIME &&
            !document.answer_revision_of && (
              <AutomaticReading
                key={document.id}
                document={document}
                busy={busy}
                perform={perform}
                onReviewAnswers={() =>
                  answerList.current?.scrollIntoView?.({
                    block: "start",
                    behavior: "smooth",
                  })
                }
                onPageSelect={(page) => showPage(page)}
                reviewedPages={Object.entries(pageReviews)
                  .filter(([, status]) => status === "checked")
                  .map(([page]) => Number(page))}
                onUpdate={(value) =>
                  setDocument((current) =>
                    current?.id === value.id ? value : current,
                  )
                }
              />
            )}
          {document.identical_read_upload && (
            <div className="saved-reading-recovery" role="status">
              <span className="review-badge review-badge--working">
                Saved answers found
              </span>
              <h4>More answers are available for this same paper</h4>
              <p>
                A previous upload of this exact PDF has saved readings
                {document.identical_read_upload.additional_answers?.length
                  ? ` for ${[...new Set(document.identical_read_upload.additional_answers.map((a) => a.question_id))].join(", ")}`
                  : ""}
                . Open them to continue checking. No new AI charge.
              </p>
              <button disabled={busy} onClick={openSavedReadings}>
                Open saved answers
              </button>
            </div>
          )}
          {!document.recognition_job &&
            !document.answer_revision_of &&
            document.extraction.pages.some(
              (p) =>
                !p.text.trim() && p.flags.includes("IMAGE_CONTENT_PRESENT"),
            ) && (
              <div className="alert warning" role="status">
                <strong>
                  This scanned paper needs handwriting recognition.
                </strong>
                <p>
                  The pages are images. Unread answers are not missing answers.
                  {document.vision_enabled
                    ? "Use Read and map paper above to start automatic reading, or select a region to transcribe manually."
                    : "Select an answer region on the preview, then review a saved reading or enter its transcription below."}
                </p>
                {!document.vision_enabled && (
                  <p>
                    Automatic handwriting reading is currently off. Uploading
                    this scan does not send it to AI.
                  </p>
                )}
              </div>
            )}
          <div className="pdf-mapping-grid">
            <div ref={sourcePanel} className="paper-source-panel">
              <label>
                {document.source_mime === DOCX_MIME
                  ? "Reflowed DOCX page"
                  : document.preparation
                    ? "Prepared page"
                    : "Original page"}
                <select
                  value={pageNumber}
                  disabled={busy}
                  onChange={(e) => {
                    setPageNumber(Number(e.target.value));
                    setSelection(null);
                    setRegion(null);
                  }}
                >
                  {document.extraction.pages.map((p) => (
                    <option key={p.number} value={p.number}>
                      Page {p.number}
                      {pageReviews[p.number] === "checked"
                        ? " · Checked"
                        : " · Review needed"}
                    </option>
                  ))}
                </select>
              </label>
              {page && (
                <>
                  <div className="page-review-decision">
                    <label>
                      Page {pageNumber} review{" "}
                      <span className="required-label">Required</span>
                      <select
                        aria-label={`Page ${pageNumber} review`}
                        value={pageReviews[pageNumber] ?? ""}
                        disabled={busy}
                        onChange={(e) => {
                          setPageReviews({
                            ...pageReviews,
                            [pageNumber]: e.target.value,
                          });
                          setConfirmed(false);
                          setSubmissionKey(key());
                        }}
                      >
                        <option value="">
                          Choose after checking this page
                        </option>
                        <option value="checked">
                          I checked this page and its answers
                        </option>
                        <option value="needs_review">
                          This page still needs checking
                        </option>
                      </select>
                    </label>
                    <p>
                      Viewing a page does not mark it checked. Choose a review
                      status after inspecting it.
                    </p>
                    {unreviewedPages.some((p) => p.number !== pageNumber) && (
                      <button
                        type="button"
                        className="secondary"
                        disabled={busy}
                        onClick={() =>
                          showPage(
                            unreviewedPages.find(
                              (p) => p.number !== pageNumber,
                            )!.number,
                          )
                        }
                      >
                        Next page to review
                      </button>
                    )}
                  </div>
                  <PDFSource
                    documentId={document.id}
                    preparation={document.preparation ?? undefined}
                    sourceKind={
                      document.source_mime === DOCX_MIME
                        ? "docx"
                        : document.source_mime?.startsWith("image/")
                          ? "image"
                          : "pdf"
                    }
                    initialPage={pageNumber}
                    selection={region}
                    onRegionChange={
                      document.transcription_supported ? setRegion : undefined
                    }
                  />
                  {document.transcription_supported ? (
                    <div ref={reviewPanel} className="reading-review-panel">
                      <HandwritingPanel
                        expanded={manualOpen}
                        document={document}
                        page={pageNumber}
                        questionId={target}
                        region={region}
                        busy={busy}
                        perform={perform}
                        onQuestionChange={setTarget}
                        onRegionChange={setRegion}
                        onRestoreRegion={(number, box, id) => {
                          setPageNumber(number);
                          setRegion(box);
                          setTarget(id);
                        }}
                        onAttach={attach}
                        reviewRequest={reviewRequest}
                        reviewSequence={reviewSequence}
                        onProposal={updateProposal}
                      />
                    </div>
                  ) : (
                    <p className="muted">
                      Region transcription is unavailable for this source. DOCX
                      uses a reflowed text preview; compare its text with the
                      original Word file.
                    </p>
                  )}

                  {!!page.text.trim() && (
                    <>
                      <label>
                        Extracted text — select a range to correct a mapping
                        <textarea
                          aria-label="Extracted page text"
                          readOnly
                          rows={12}
                          className="code"
                          value={page.text}
                          onSelect={(e) => {
                            const input = e.currentTarget;
                            const start = Array.from(
                              page.text.slice(0, input.selectionStart),
                            ).length;
                            const end = Array.from(
                              page.text.slice(0, input.selectionEnd),
                            ).length;
                            setSelection(
                              end > start
                                ? { page: page.number, start, end }
                                : null,
                            );
                          }}
                        />
                      </label>
                    </>
                  )}
                  {!!page.text.trim() && (
                    <div className="selection-tools">
                      <label>
                        Assign selected text to
                        <select
                          value={target}
                          disabled={busy}
                          onChange={(e) => setTarget(e.target.value)}
                        >
                          {answers.map((a) => (
                            <option key={a.question_id} value={a.question_id}>
                              {a.question_id}
                            </option>
                          ))}
                        </select>
                      </label>
                      <button
                        className="secondary"
                        disabled={busy || !selection}
                        onClick={() => assign(false)}
                      >
                        Replace mapping
                      </button>
                      <button
                        className="secondary"
                        disabled={busy || !selection}
                        onClick={() => assign(true)}
                      >
                        Append to mapping
                      </button>
                    </div>
                  )}
                </>
              )}
            </div>
            <div className="mapping-answers" ref={answerList}>
              <h3>Answers to review</h3>
              <p className="answer-key">
                <span className="review-badge review-badge--help">
                  Not read
                </span>
                <span className="review-badge review-badge--review">
                  Needs checking
                </span>
                <span className="review-badge review-badge--checked">
                  Checked
                </span>
              </p>
              {answers.map((answer) => (
                <article
                  className={`answer-field answer-card answer-card--${answerReviewState(answer)}`}
                  data-question-id={answer.question_id}
                  key={answer.question_id}
                >
                  <div className="row">
                    <strong className="answer-question-title">
                      {answer.question_id}
                    </strong>
                    <span
                      className={`review-badge review-badge--${answerReviewState(answer)}`}
                    >
                      {reviewLabels[answerReviewState(answer)]}
                    </span>
                  </div>
                  <details className="answer-status-options">
                    <summary>Change answer status</summary>
                    <label>
                      Answer status
                      <select
                        aria-label={`${answer.question_id} document answer status`}
                        value={answer.status}
                        disabled={busy}
                        onChange={(e) => {
                          const status = e.target.value as Status;
                          const ranges = ["missing", "blank"].includes(status)
                            ? []
                            : answer.ranges.length
                              ? answer.ranges
                              : [{ page: pageNumber, start: 0, end: 0 }];
                          edit(answer.question_id, {
                            status,
                            ranges,
                            transcription_ids:
                              status === "missing"
                                ? []
                                : answer.transcription_ids,
                          });
                        }}
                      >
                        {[
                          "answered",
                          "blank",
                          "missing",
                          "ambiguous",
                          "illegible",
                          "crossed_out",
                        ].map((s) => (
                          <option key={s} value={s}>
                            {s === "ambiguous"
                              ? (document.reading_suggestions ?? []).some(
                                  (r) =>
                                    r.question_id === answer.question_id &&
                                    !isChecked(r),
                                )
                                ? "AI draft — review needed"
                                : "Needs reading / unclear"
                              : readable(s)}
                          </option>
                        ))}
                      </select>
                    </label>
                  </details>
                  {unreadSavedParts(answer).length > 0 &&
                    (document.reading_suggestions ?? []).some(
                      (r) => r.question_id === answer.question_id,
                    ) && (
                      <div className="partial-reading-warning">
                        <strong>Part of this answer has not been read</strong>
                        <p>
                          Still needs reading: page
                          {unreadSavedParts(answer).length === 1
                            ? ""
                            : "s"}{" "}
                          {unreadSavedParts(answer)
                            .map((part) => part.page)
                            .join(", ")}
                          .
                        </p>
                        <button
                          className="secondary"
                          disabled={busy}
                          onClick={openSavedReadings}
                        >
                          Open saved {answer.question_id} answers
                        </button>
                      </div>
                    )}
                  {(answer.ranges.length > 0 ||
                    !(document.reading_suggestions ?? []).some(
                      (r) => r.question_id === answer.question_id,
                    )) &&
                    (answer.ranges.some((r) => r.end > r.start) ? (
                      <pre className="mapped-text">
                        {answer.ranges
                          .map((r) => excerpt(document, r))
                          .join("\n")}
                      </pre>
                    ) : (
                      !answer.transcription_ids?.length && (
                        <div className="answer-not-read">
                          <strong>
                            {answer.question_id} has not been read
                          </strong>
                          <p>
                            No answer text was recovered for this question. This
                            does not mean the student left it blank.
                          </p>
                          {document.identical_read_upload &&
                            (!document.identical_read_upload
                              .additional_answers ||
                              document.identical_read_upload.additional_answers.some(
                                (a) => a.question_id === answer.question_id,
                              )) && (
                              <button
                                disabled={busy}
                                onClick={openSavedReadings}
                              >
                                Open saved {answer.question_id} answers
                              </button>
                            )}
                          <button
                            className="secondary"
                            disabled={busy}
                            onClick={() =>
                              showPage(
                                document.identical_read_upload?.additional_answers?.find(
                                  (a) => a.question_id === answer.question_id,
                                )?.page ?? pageNumber,
                                answer.question_id,
                              )
                            }
                          >
                            Find {answer.question_id} on the paper
                          </button>
                        </div>
                      )
                    ))}
                  {(document.reading_suggestions ?? [])
                    .filter(
                      (r) =>
                        r.question_id === answer.question_id && !isChecked(r),
                    )
                    .map((request) => (
                      <div className="ai-mapping-draft" key={request.id}>
                        <strong>Draft answer · page {request.page}</strong>
                        <pre className="mapped-text">
                          {request.proposal?.text ||
                            "No legible answer proposed."}
                        </pre>
                        {!!request.proposal?.uncertainties.length && (
                          <p className="pdf-flags">
                            Check {request.proposal.uncertainties.length}{" "}
                            unclear passage
                            {request.proposal.uncertainties.length === 1
                              ? ""
                              : "s"}{" "}
                            against the paper.
                          </p>
                        )}
                        <button
                          className="secondary"
                          disabled={busy}
                          onClick={() => reviewReading(request)}
                        >
                          Check {answer.question_id} · page {request.page}
                        </button>
                      </div>
                    ))}
                  {(document.reading_failures ?? [])
                    .filter((r) => r.question_id === answer.question_id)
                    .map((request) => (
                      <p className="alert warning" key={request.id}>
                        The reading for page {request.page} could not be
                        validated. Check this question’s image and enter its
                        text or request a new reading.
                      </p>
                    ))}
                  {answer.transcription_ids?.map((id) => (
                    <div className="mapping-range" key={id}>
                      <span>
                        Checked answer ·{" "}
                        {transcriptions[id]?.text || id.slice(0, 8)}
                      </span>
                      <button
                        className="text-button"
                        disabled={busy}
                        onClick={() =>
                          edit(answer.question_id, {
                            transcription_ids: answer.transcription_ids!.filter(
                              (value) => value !== id,
                            ),
                          })
                        }
                      >
                        Remove checked answer
                      </button>
                    </div>
                  ))}
                  {answer.ranges.map((range, i) => (
                    <div className="mapping-range" key={i}>
                      <span>
                        Page {range.page} · characters {range.start}–{range.end}
                      </span>
                      <button
                        className="text-button"
                        aria-label={`Remove ${answer.question_id} source ${i + 1}`}
                        disabled={busy}
                        onClick={() =>
                          edit(answer.question_id, {
                            ranges: answer.ranges.filter((_, j) => i !== j),
                          })
                        }
                      >
                        Remove
                      </button>
                    </div>
                  ))}
                </article>
              ))}
            </div>
          </div>
          <details className="document-diagnostics">
            <summary>Document details</summary>
            <p>
              {[
                ...new Set([
                  ...document.extraction.flags,
                  ...document.mapping_flags,
                ]),
              ]
                .map(readable)
                .join(" · ") || "No document warnings."}
            </p>
          </details>
          <form
            className="confirm-mapping"
            onSubmit={(e) => {
              e.preventDefault();
              void perform(async () => {
                const result = await api.json<{ id: string }>(
                  `/documents/${document.id}/confirm`,
                  "POST",
                  {
                    expected_revision: document.revision,
                    confirmed: true,
                    pseudonym,
                    idempotency_key: submissionKey,
                    answers,
                    page_reviews: document.extraction.pages.map((p) => ({
                      page: p.number,
                      status: pageReviews[p.number],
                    })),
                  },
                );
                setDocument({
                  ...document,
                  state: "CONFIRMED",
                  submission_id: result.id,
                });
                setPending((rows) => rows.filter((p) => p.id !== document.id));
                await refresh();
              });
            }}
          >
            <h3>Finish preparing this paper</h3>
            <div
              id={`paper-submit-requirements-${document.id}`}
              className={`paper-readiness ${submissionRequirements.length ? "paper-readiness--pending" : "paper-readiness--ready"}`}
              role="status"
              aria-live="polite"
            >
              <strong>
                {submissionRequirements.length
                  ? "To enable Add paper for grading:"
                  : "Ready to add this paper"}
              </strong>
              {submissionRequirements.length > 0 && (
                <ul>
                  {submissionRequirements.map((requirement) => (
                    <li key={requirement}>{requirement}</li>
                  ))}
                </ul>
              )}
            </div>
            <div className="paper-page-checklist">
              <strong>
                Page reviews: {pages.length - unreviewedPages.length} of{" "}
                {pages.length} recorded
              </strong>
              <div
                className="page-review-shortcuts"
                role="group"
                aria-label="Page review progress"
              >
                {pages.map((page) => (
                  <button
                    type="button"
                    key={page.number}
                    disabled={busy}
                    className={`page-review-shortcut page-review-shortcut--${pageReviews[page.number] === "checked" ? "checked" : pageReviews[page.number] === "needs_review" ? "review" : "pending"}`}
                    aria-label={`Review page ${page.number}: ${pageReviews[page.number] === "checked" ? "checked" : pageReviews[page.number] === "needs_review" ? "needs attention" : "not reviewed"}`}
                    onClick={() => showPage(page.number)}
                  >
                    <span aria-hidden="true">
                      {pageReviews[page.number] === "checked"
                        ? "✓ "
                        : pageReviews[page.number] === "needs_review"
                          ? "! "
                          : "○ "}
                    </span>
                    Page {page.number}
                  </button>
                ))}
              </div>
              {pagesNeedingAttention.length > 0 && (
                <p>
                  {pagesNeedingAttention.length} page
                  {pagesNeedingAttention.length === 1 ? "" : "s"} still need
                  attention and will stay flagged for review.
                </p>
              )}
            </div>
            {unsavedReadings.length > 0 && (
              <div className="unsaved-answer-reminder">
                <strong>
                  {unsavedReadings.length} draft answer
                  {unsavedReadings.length === 1 ? " is" : "s are"} not saved as
                  checked text.
                </strong>
                <p>
                  Check and save these drafts before adding the paper. Only
                  checked text is included for grading; unclear answers stay
                  unresolved.
                </p>
                <button
                  type="button"
                  className="secondary"
                  disabled={busy}
                  onClick={() => reviewReading(unsavedReadings[0])}
                >
                  Check next draft answer
                </button>
              </div>
            )}
            <label>
              Student label
              <input
                required
                value={pseudonym}
                maxLength={80}
                disabled={busy}
                onChange={(e) => {
                  setPseudonym(e.target.value);
                  setSubmissionKey(key());
                }}
                placeholder="e.g. paper-001"
              />
            </label>
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={confirmed}
                disabled={busy}
                onChange={(e) => setConfirmed(e.target.checked)}
              />
              I checked every page and matched the answers to the correct
              questions.
            </label>
            <p className="fine-print">
              Unread or unclear answers will need review before final marks can
              be approved.
            </p>
            <button
              type="submit"
              aria-describedby={`paper-submit-requirements-${document.id}`}
              title={
                busy
                  ? "Please wait for the current action to finish."
                  : submissionRequirements.join(" ") ||
                    "Add this paper to the grading list"
              }
              disabled={busy || submissionRequirements.length > 0}
            >
              Add paper for grading
            </button>
            <p className="fine-print">
              Adding the paper does not start a paid grading request.
            </p>
          </form>
        </>
      )}
    </section>
  );
}
