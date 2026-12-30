import { useEffect, useState } from "react";
import { api } from "./api";
import type { Rubric, RubricAIRequest, RubricAIProposal } from "./api";

export default function RubricAIReview({
  rubric,
  busy,
  locked,
  onChange,
}: {
  rubric: Rubric;
  busy: boolean;
  locked: boolean;
  onChange: (rubric: Rubric) => void;
}) {
  const requestId = rubric.source?.ai_request_id;
  const [proposal, setProposal] = useState<RubricAIProposal | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setProposal(null);
    setError("");
    if (requestId)
      void api
        .json<RubricAIRequest>(`/rubric-ai-drafts/${requestId}`)
        .then((row) => {
          if (active) {
            setProposal(row.proposal);
            if (!row.proposal)
              setError("The linked AI proposal is unavailable.");
          }
        })
        .catch((e: Error) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [requestId]);
  if (!requestId) return null;
  return (
    <div className="card">
      <h3>AI review items</h3>
      <p>
        Correct the draft as needed, then record how you resolved each item. The
        server checks these resolutions before approval.
      </p>
      {error && <p role="alert">{error}</p>}
      {proposal?.gaps.map((gap) => (
        <label key={gap.id}>
          {gap.id}
          {gap.question_id ? ` · ${gap.question_id}` : ""}: {gap.description}
          <textarea
            aria-label={`Resolution for ${gap.id}`}
            rows={2}
            maxLength={2000}
            value={rubric.source?.gap_resolutions?.[gap.id] ?? ""}
            disabled={busy || locked}
            onChange={(e) => {
              const next = structuredClone(rubric);
              const reasons = { ...next.source!.gap_resolutions };
              if (e.target.value) reasons[gap.id] = e.target.value;
              else delete reasons[gap.id];
              next.source!.gap_resolutions = reasons;
              next.source!.reviewed = false;
              const flags = new Set(next.unresolved_flags ?? []);
              if (e.target.value.trim().length >= 3)
                flags.delete(`AI_GAP:${gap.id}`);
              else flags.add(`AI_GAP:${gap.id}`);
              flags.add("SOURCE_REVIEW_REQUIRED");
              next.unresolved_flags = [...flags];
              onChange(next);
            }}
          />
        </label>
      ))}
      {proposal && !proposal.gaps.length && (
        <p>
          No additional gaps were reported. Review the complete proposal against
          the source before approval.
        </p>
      )}
    </div>
  );
}
