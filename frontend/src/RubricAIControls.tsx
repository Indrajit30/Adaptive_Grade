import { useEffect, useState } from "react";
import { api, key, readable } from "./api";
import type { Rubric, RubricAIRequest, RubricImport } from "./api";

export default function RubricAIControls({
  document,
  linkedRequestId,
  assignmentCap,
  busy,
  perform,
  onDraft,
  onSelect,
}: {
  document: RubricImport;
  linkedRequestId?: string | null;
  assignmentCap: string;
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  onDraft: (rubric: Rubric) => void;
  onSelect: (request: RubricAIRequest | null) => void;
}) {
  const [requests, setRequests] = useState<RubricAIRequest[]>([]);
  const [selected, setSelected] = useState<RubricAIRequest | null>(null);
  const [token, setToken] = useState(key);
  const [sent, setSent] = useState(false);
  const [authorized, setAuthorized] = useState(false);
  const [material, setMaterial] = useState(false);
  const [cap, setCap] = useState("0.10");
  const [error, setError] = useState("");
  const limit = Math.min(
    Number(assignmentCap),
    Number(document.ai_request_limit_usd ?? assignmentCap),
  );
  useEffect(() => {
    let active = true;
    setSelected(null);
    setRequests([]);
    setToken(key());
    setSent(false);
    setAuthorized(false);
    setMaterial(false);
    setError("");
    setCap(Math.min(0.1, limit).toString());
    void api
      .json<RubricAIRequest[]>(`/rubric-imports/${document.id}/ai-drafts`)
      .then(async (rows) => {
        let saved = rows.find((row) => row.id === linkedRequestId) ?? null;
        if (linkedRequestId && !saved)
          saved = await api.json<RubricAIRequest>(
            `/rubric-ai-drafts/${linkedRequestId}`,
          );
        if (active) {
          setRequests(rows);
          setSelected(saved);
          onSelect(saved);
        }
      })
      .catch((e: Error) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [document.id, linkedRequestId]);
  const enabled = !!document.ai_enabled;
  return (
    <section aria-label="AI rubric drafting">
      <h3>AI-assisted draft</h3>
      <p>
        Interpret extracted text from other marking-scheme layouts. Every
        proposal still needs source review and instructor approval. Scans are
        not transcribed by this feature.
      </p>
      {!enabled && (
        <p className="alert">
          Paid AI drafting is disabled on this server. Local suggestions and
          manual editing remain available.
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      <p className="fine-print">
        Model: {document.ai_model ?? "not configured"}. Request limit: ${limit}.
        Token-based costs are estimates.
      </p>
      <label>
        Drafting spend cap (USD)
        <input
          type="number"
          min="0.000001"
          step="0.01"
          max={limit}
          value={cap}
          disabled={busy || sent || !enabled}
          onChange={(e) => setCap(e.target.value)}
        />
      </label>
      <label>
        <input
          type="checkbox"
          checked={authorized}
          disabled={busy || sent || !enabled}
          onChange={(e) => setAuthorized(e.target.checked)}
        />
        I authorize paid AI reading for this rubric draft.
      </label>
      <label>
        <input
          type="checkbox"
          checked={material}
          disabled={busy || sent || !enabled}
          onChange={(e) => setMaterial(e.target.checked)}
        />
        I am authorized to send this marking-scheme text to OpenAI.
      </label>
      <button
        disabled={
          busy ||
          !enabled ||
          !authorized ||
          !material ||
          !(Number(cap) > 0 && Number(cap) <= limit)
        }
        onClick={() =>
          void perform(async () => {
            setSent(true);
            const result = await api.json<RubricAIRequest>(
              `/rubric-imports/${document.id}/ai-drafts`,
              "POST",
              {
                idempotency_key: token,
                spend_cap_usd: cap,
                allow_live: authorized,
                content_authorized: material,
              },
            );
            setSelected(result);
            onSelect(result);
            setRequests((rows) => [
              result,
              ...rows.filter((r) => r.id !== result.id),
            ]);
          })
        }
      >
        {sent
          ? "Retrieve this request (no new call)"
          : "Generate AI draft (paid)"}
      </button>
      {sent && (
        <button
          className="text-button"
          disabled={busy}
          onClick={() => {
            setToken(key());
            setSent(false);
            setAuthorized(false);
            setMaterial(false);
          }}
        >
          Prepare a new paid request
        </button>
      )}
      {!!requests.length && (
        <label>
          Saved AI requests
          <select
            value={selected?.id ?? ""}
            disabled={busy}
            onChange={(e) => {
              const row = requests.find((r) => r.id === e.target.value) ?? null;
              setSelected(row);
              onSelect(row);
            }}
          >
            <option value="">Choose a request</option>
            {requests.map((r, i) => (
              <option value={r.id} key={r.id}>
                Draft {requests.length - i} · {readable(r.status ?? "unknown")}
              </option>
            ))}
          </select>
        </label>
      )}
      {selected && (
        <>
          <p>
            Status: {readable(selected.status)}
            {selected.error_code ? ` · ${readable(selected.error_code)}` : ""}
          </p>
          <p>
            Estimated usage cost:{" "}
            {selected.actual_cost_usd === null
              ? "pending"
              : `$${selected.actual_cost_usd}`}
            {Number(selected.reserved_cost_usd) > 0
              ? ` · held reservation $${selected.reserved_cost_usd}`
              : ""}
          </p>
          {selected.status === "STARTED" && (
            <p>
              Processing or awaiting recovery. Reopen this saved request to
              check its status; do not create a new request to retry it.
            </p>
          )}
          <button
            className="secondary"
            disabled={busy}
            onClick={() =>
              void perform(async () => {
                const row = await api.json<RubricAIRequest>(
                  `/rubric-ai-drafts/${selected.id}`,
                );
                setSelected(row);
                onSelect(row);
                setRequests((rows) =>
                  rows.map((r) => (r.id === row.id ? row : r)),
                );
              })
            }
          >
            Refresh saved request
          </button>
          {selected.proposal && (
            <>
              <p>
                {selected.proposal.gaps.length} review items require correction
                or a documented resolution.
              </p>
              <details>
                <summary>AI source citations and page coverage</summary>
                {selected.proposal.pages.map((p) => (
                  <p key={p.source_id}>
                    {p.source_id}: {readable(p.disposition)}
                  </p>
                ))}
                {selected.proposal.citations.map((c, i) => (
                  <blockquote key={i}>
                    {c.question_id}
                    {c.criterion_id ? ` / ${c.criterion_id}` : ""} · page{" "}
                    {c.page}: {c.quote}
                  </blockquote>
                ))}
              </details>
              <button
                disabled={busy}
                onClick={() => {
                  const draft = structuredClone(selected.proposal!.draft);
                  draft.source = {
                    document_id: document.id,
                    sha256: document.sha256,
                    reviewed: false,
                    ai_request_id: selected.id,
                    gap_resolutions: {},
                    references: selected.proposal!.references,
                  };
                  onDraft(draft);
                }}
              >
                Use AI proposal in a new draft
              </button>
            </>
          )}
        </>
      )}
    </section>
  );
}
