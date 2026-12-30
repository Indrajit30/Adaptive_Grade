import { useEffect, useRef, useState } from "react";
import { api, key, readable } from "./api";
import type {
  BoundingBox,
  ConfirmedTranscription,
  PDFDocument,
  Status,
  TranscriptionRequest,
} from "./api";

export default function HandwritingPanel({
  document,
  page,
  questionId,
  region,
  busy,
  perform,
  onQuestionChange,
  onRegionChange,
  onRestoreRegion,
  onAttach,
  onProposal,
  reviewRequest,
  reviewSequence = 0,
  expanded = false,
}: {
  expanded?: boolean;
  reviewRequest?: TranscriptionRequest | null;
  reviewSequence?: number;
  onProposal?: (request: TranscriptionRequest) => void;
  document: PDFDocument;
  page: number;
  questionId: string;
  region: BoundingBox | null;
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  onQuestionChange: (id: string) => void;
  onRegionChange: (box: BoundingBox) => void;
  onRestoreRegion: (page: number, box: BoundingBox, question: string) => void;
  onAttach: (row: ConfirmedTranscription) => void;
}) {
  const [coordinates, setCoordinates] = useState(["0", "0", "1", "1"]);
  const [text, setText] = useState("");
  const [status, setStatus] = useState<Status>("answered");
  const [reason, setReason] = useState("");
  const [reviewed, setReviewed] = useState(false);
  const [saved, setSaved] = useState<ConfirmedTranscription[]>([]);
  const [requests, setRequests] = useState<TranscriptionRequest[]>([]);
  const [chosen, setChosen] = useState<TranscriptionRequest | null>(null);
  const [aiSource, setAISource] = useState<TranscriptionRequest | null>(null);
  const [error, setError] = useState("");
  const [saveToken, setSaveToken] = useState(key);
  const [requestToken, setRequestToken] = useState(key);
  const [sent, setSent] = useState(false);
  const [paid, setPaid] = useState(false);
  const [authorized, setAuthorized] = useState(false);
  const [cap, setCap] = useState("0.10");
  const regionKey = region?.join(",") ?? "";
  const lastContext = useRef(`${document.id}:${page}:${questionId}`);
  useEffect(() => {
    let active = true;
    setSaved([]);
    setRequests([]);
    setChosen(null);
    setAISource(null);
    setError("");
    setText("");
    setStatus("answered");
    setReason("");
    setReviewed(false);
    void Promise.all([
      api.json<ConfirmedTranscription[]>(
        `/documents/${document.id}/transcriptions`,
      ),
      api.json<TranscriptionRequest[]>(
        `/documents/${document.id}/transcription-requests`,
      ),
    ])
      .then(([rows, jobs]) => {
        if (active) {
          setSaved(rows);
          setRequests(jobs);
        }
      })
      .catch((e: Error) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [document.id]);
  useEffect(() => {
    if (!reviewRequest?.proposal || reviewRequest.document_id !== document.id)
      return;
    setChosen(reviewRequest);
    setAISource(reviewRequest);
    setText(reviewRequest.proposal.text);
    setStatus(reviewRequest.proposal.status);
    setReason("");
    setReviewed(false);
  }, [document.id, reviewRequest, reviewSequence]);
  useEffect(() => {
    const context = `${document.id}:${page}:${questionId}`;
    if (lastContext.current === context) return;
    lastContext.current = context;
    const reading = [reviewRequest, chosen].find(
      (row) =>
        row?.document_id === document.id &&
        row.page === page &&
        row.question_id === questionId &&
        row.proposal,
    );
    setChosen(reading ?? null);
    setAISource(reading ?? null);
    setText(reading?.proposal?.text ?? "");
    setStatus(reading?.proposal?.status ?? "answered");
    setReason("");
    setReviewed(false);
  }, [document.id, page, questionId, reviewRequest, chosen]);
  useEffect(() => {
    if (region) setCoordinates(region.map(String));
    setRequestToken(key());
    setSent(false);
    setPaid(false);
    setAuthorized(false);
  }, [document.id, page, questionId, regionKey]);
  useEffect(() => {
    setReviewed(false);
    setSaveToken(key());
  }, [text, status, reason, questionId, page, regionKey, aiSource?.id]);
  const matching =
    !aiSource ||
    (aiSource.document_id === document.id &&
      aiSource.question_id === questionId &&
      aiSource.page === page &&
      aiSource.bbox.join(",") === regionKey);
  const limit = Number(document.transcription_request_limit_usd ?? "5");
  return (
    <details className="handwriting-panel" open={expanded || !!reviewRequest}>
      <summary>Check or edit an answer</summary>
      <p>
        Draw a box around the answer on the paper, or use the whole page. Then
        check or type the answer below.
      </p>
      {error && <p role="alert">{error}</p>}
      <div className="manual-selection-actions">
        <button
          className="secondary"
          disabled={busy}
          onClick={() => onRegionChange([0, 0, 1, 1])}
        >
          Use whole page
        </button>
        <span>
          {region
            ? `Answer area selected on page ${page}`
            : "Select an answer area on the paper."}
        </span>
      </div>
      <label>
        Question
        <select
          value={questionId}
          disabled={busy}
          onChange={(e) => onQuestionChange(e.target.value)}
        >
          {document.questions.map((q) => (
            <option key={q.id} value={q.id}>
              {q.id}
            </option>
          ))}
        </select>
      </label>
      <h4>Check the answer text</h4>
      {aiSource?.proposal?.uncertainties.map((u, i) => (
        <p className="unclear-passage" key={i}>
          <mark>{u.quote}</mark>: {u.description}
        </p>
      ))}
      {aiSource && (
        <p>
          Reviewing {aiSource.question_id} · page {aiSource.page}.{" "}
          <button
            className="text-button"
            disabled={busy}
            onClick={() => setAISource(null)}
          >
            Enter manually instead
          </button>
        </p>
      )}
      {!matching && (
        <p className="alert">
          The selected AI proposal belongs to another region. Restore its region
          using “Review this saved reading”, or type the answer yourself.
        </p>
      )}
      <label>
        Answer text — check and edit
        <textarea
          aria-label="Transcribed answer"
          rows={6}
          maxLength={20000}
          disabled={busy}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </label>
      <label>
        Answer reading status
        <select
          value={status}
          disabled={busy}
          onChange={(e) => setStatus(e.target.value as Status)}
        >
          {["answered", "blank", "ambiguous", "illegible", "crossed_out"].map(
            (s) => (
              <option key={s} value={s}>
                {s === "answered"
                  ? "Readable answer"
                  : s === "blank"
                    ? "Blank — no answer written"
                    : s === "ambiguous"
                      ? "Still unclear"
                      : s === "illegible"
                        ? "Cannot read the writing"
                        : "Crossed out"}
              </option>
            ),
          )}
        </select>
      </label>
      <label>
        What did you check or correct?{aiSource ? " (required)" : ""}
        <textarea
          rows={2}
          maxLength={2000}
          value={reason}
          disabled={busy}
          onChange={(e) => setReason(e.target.value)}
        />
      </label>
      <label className="checkbox-label">
        <input
          type="checkbox"
          checked={reviewed}
          disabled={busy}
          onChange={(e) => setReviewed(e.target.checked)}
        />
        I checked this answer against the original page.
      </label>
      <p className="fine-print">
        Keep unreadable symbols as [unclear] and choose “Still unclear”. Choose
        “Blank” only after checking that no answer was written.
      </p>
      <button
        disabled={
          busy ||
          !region ||
          !reviewed ||
          !matching ||
          (status === "answered" &&
            (!text.trim() || text.toLowerCase().includes("[unclear]"))) ||
          (status === "blank" && !!text.trim()) ||
          (!!aiSource && reason.trim().length < 3)
        }
        onClick={() =>
          void perform(async () => {
            const row = await api.json<ConfirmedTranscription>(
              `/documents/${document.id}/transcriptions`,
              "POST",
              {
                idempotency_key: saveToken,
                question_id: questionId,
                page,
                bbox: region,
                text,
                status,
                reviewed: true,
                ai_request_id: aiSource?.id ?? null,
                reason,
              },
            );
            setSaved((rows) => [
              ...rows.filter((item) => item.id !== row.id),
              row,
            ]);
            onAttach(row);
          })
        }
      >
        Save checked answer
      </button>
      <details className="answer-tools">
        <summary>More options</summary>
        <details className="precise-selection">
          <summary>Fine-tune selection (optional)</summary>
          <p className="fine-print">
            These numbers describe the edges of the selected box. Drawing on the
            paper sets them for you.
          </p>
          <div className="region-coordinates">
            {["Left", "Top", "Right", "Bottom"].map((label, index) => (
              <label key={label}>
                {label} (0–1)
                <input
                  aria-label={`Region ${label.toLowerCase()}`}
                  type="number"
                  min="0"
                  max="1"
                  step="0.01"
                  disabled={busy}
                  value={coordinates[index]}
                  onChange={(e) =>
                    setCoordinates((prior) =>
                      prior.map((v, i) => (i === index ? e.target.value : v)),
                    )
                  }
                />
              </label>
            ))}
          </div>
          <button
            className="secondary"
            disabled={busy}
            onClick={() => {
              const box = coordinates.map(Number) as BoundingBox;
              if (
                coordinates.some((v) => v === "") ||
                !(
                  0 <= box[0] &&
                  box[0] < box[2] &&
                  box[2] <= 1 &&
                  0 <= box[1] &&
                  box[1] < box[3] &&
                  box[3] <= 1
                )
              ) {
                setError("Enter a valid region within the original page.");
                return;
              }
              setError("");
              onRegionChange(box);
            }}
          >
            Use region coordinates
          </button>
        </details>
        <details>
          <summary>Ask AI to read this answer (paid)</summary>
          <p>
            Only the selected answer area is sent. This costs extra and does not
            grade the answer.
          </p>
          {!document.vision_enabled && (
            <p className="alert">
              New AI reading is currently off. You can review saved proposals
              below, or enter and check the transcription manually.
            </p>
          )}
          <label>
            Maximum cost for this reading (US$)
            <input
              type="number"
              min="0.000001"
              max={limit}
              step="0.01"
              value={cap}
              disabled={busy || sent || !document.vision_enabled}
              onChange={(e) => setCap(e.target.value)}
            />
          </label>
          <label>
            <input
              type="checkbox"
              checked={paid}
              disabled={busy || sent || !document.vision_enabled}
              onChange={(e) => setPaid(e.target.checked)}
            />
            I authorize paid AI transcription for this selected region.
          </label>
          <label>
            <input
              type="checkbox"
              checked={authorized}
              disabled={busy || sent || !document.vision_enabled}
              onChange={(e) => setAuthorized(e.target.checked)}
            />
            I am authorized to send this answer crop to OpenAI.
          </label>
          <button
            disabled={
              busy ||
              !document.vision_enabled ||
              !region ||
              !paid ||
              !authorized ||
              !(Number(cap) > 0 && Number(cap) <= limit)
            }
            onClick={() =>
              void perform(async () => {
                setSent(true);
                const result = await api.json<TranscriptionRequest>(
                  `/documents/${document.id}/transcription-requests`,
                  "POST",
                  {
                    idempotency_key: requestToken,
                    question_id: questionId,
                    page,
                    bbox: region,
                    spend_cap_usd: cap,
                    allow_live: paid,
                    content_authorized: authorized,
                  },
                );
                setChosen(result);
                onProposal?.(result);
                setRequests((rows) => [
                  result,
                  ...rows.filter((row) => row.id !== result.id),
                ]);
              })
            }
          >
            {sent ? "Show saved reading" : "Read selected answer"}
          </button>
          {sent && (
            <button
              className="text-button"
              disabled={busy}
              onClick={() => {
                setRequestToken(key());
                setSent(false);
                setPaid(false);
                setAuthorized(false);
              }}
            >
              Start another reading
            </button>
          )}
        </details>
        {!!requests.length && (
          <details className="reading-history">
            <summary>Earlier readings ({requests.length})</summary>
            <label>
              Choose a saved reading
              <select
                value={chosen?.id ?? ""}
                disabled={busy}
                onChange={(e) =>
                  setChosen(
                    requests.find((r) => r.id === e.target.value) ?? null,
                  )
                }
              >
                <option value="">Choose a reading</option>
                {requests.map((row, index) => (
                  <option key={row.id} value={row.id}>
                    Reading {requests.length - index} · {row.question_id} · page{" "}
                    {row.page} · {row.proposal ? "Available" : "Needs help"}
                  </option>
                ))}
              </select>
            </label>
          </details>
        )}
        {chosen && (
          <div className="reading-review-context">
            <details className="reading-details">
              <summary>Reading notes and cost</summary>
              <p>
                {readable(chosen.status)}
                {chosen.error_code ? ` · ${readable(chosen.error_code)}` : ""}
              </p>
              <p>
                Estimated usage cost:{" "}
                {chosen.actual_cost_usd === null
                  ? "pending"
                  : `$${chosen.actual_cost_usd}`}
                {Number(chosen.reserved_cost_usd) > 0
                  ? ` · held $${chosen.reserved_cost_usd}`
                  : ""}
              </p>
              <button
                className="secondary"
                disabled={busy}
                onClick={() =>
                  void perform(async () => {
                    const row = await api.json<TranscriptionRequest>(
                      `/transcription-requests/${chosen.id}`,
                    );
                    setChosen(row);
                    onProposal?.(row);
                    setRequests((rows) =>
                      rows.map((r) => (r.id === row.id ? row : r)),
                    );
                  })
                }
              >
                Refresh saved reading
              </button>
              <p>{chosen.proposal?.notes}</p>
            </details>
            {chosen.proposal && (
              <>
                <details className="selected-answer-image">
                  <summary>Compare selected answer image</summary>
                  <img
                    className="transcription-crop"
                    src={`/api/v1/transcription-requests/${chosen.id}/crop`}
                    alt="Exact crop sent for transcription"
                  />
                </details>
                {(aiSource?.id !== chosen.id || !matching) && (
                  <button
                    disabled={busy}
                    onClick={() => {
                      onRestoreRegion(
                        chosen.page,
                        chosen.bbox,
                        chosen.question_id,
                      );
                      setAISource(chosen);
                      setText(chosen.proposal!.text);
                      setStatus(chosen.proposal!.status);
                      setReason("");
                      setReviewed(false);
                    }}
                  >
                    Review this saved reading
                  </button>
                )}
              </>
            )}
          </div>
        )}
        {!!saved.length && (
          <details>
            <summary>Saved checked answers ({saved.length})</summary>
            {saved.map((row) => (
              <div key={row.id}>
                <p>
                  {row.question_id} · page {row.page} · {readable(row.status)}
                </p>
                <pre className="mapped-text">
                  {row.text || "(No transcribed text)"}
                </pre>
                <button
                  className="secondary"
                  disabled={busy}
                  onClick={() => onAttach(row)}
                >
                  Use checked {row.question_id} · page {row.page}
                </button>
              </div>
            ))}
          </details>
        )}
      </details>
    </details>
  );
}
