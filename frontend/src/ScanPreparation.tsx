import { useEffect, useState } from "react";
import { api, key } from "./api";
import type { PDFDocument, PreparedPage } from "./api";

export default function ScanPreparation({
  assignmentId,
  documents,
  pending,
  busy,
  perform,
  onPrepared,
  onAdd,
}: {
  assignmentId: string;
  documents: PDFDocument[];
  pending: { id: string; page_count: number }[];
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  onPrepared: (document: PDFDocument) => void;
  onAdd: (document: PDFDocument) => void;
}) {
  const [pages, setPages] = useState<PreparedPage[]>([]);
  const [token, setToken] = useState(key);
  useEffect(() => {
    setPages((old) => {
      const available = documents.flatMap((d) =>
        d.extraction.pages.map((p) => ({
          document_id: d.id,
          page: p.number,
          rotation: 0 as const,
        })),
      );
      return [
        ...old.filter((p) =>
          available.some(
            (a) => a.document_id === p.document_id && a.page === p.page,
          ),
        ),
        ...available.filter(
          (a) =>
            !old.some(
              (p) => a.document_id === p.document_id && a.page === p.page,
            ),
        ),
      ];
    });
    setToken(key());
  }, [documents]);
  const edit = (next: PreparedPage[]) => {
    setPages(next);
    setToken(key());
  };
  const move = (index: number, delta: number) => {
    const next = [...pages];
    [next[index], next[index + delta]] = [next[index + delta], next[index]];
    edit(next);
  };
  return (
    <section className="scan-preparation">
      <h3>Arrange pages for one student</h3>
      <p>
        Set the order and clockwise rotation before mapping answers. Every
        source page is kept. Applying a layout creates a new copy and resets
        mapping and page checks; saved originals and earlier transcriptions
        remain available.
      </p>
      <ol className="scan-pages">
        {pages.map((page, index) => (
          <li key={`${page.document_id}:${page.page}`}>
            <div className="scan-thumbnail">
              <img
                src={`/api/v1/documents/${page.document_id}/pages/${page.page}/preview`}
                alt={`Layout page ${index + 1}`}
                loading="lazy"
                style={{ transform: `rotate(${page.rotation}deg)` }}
              />
            </div>
            <div>
              <strong>
                Page {index + 1} · upload{" "}
                {documents.findIndex((d) => d.id === page.document_id) + 1},
                source page {page.page}
              </strong>
              <label>
                Clockwise rotation
                <select
                  aria-label={`Page ${index + 1} rotation`}
                  value={page.rotation}
                  disabled={busy}
                  onChange={(e) =>
                    edit(
                      pages.map((p, i) =>
                        i === index
                          ? {
                              ...p,
                              rotation: Number(
                                e.target.value,
                              ) as PreparedPage["rotation"],
                            }
                          : p,
                      ),
                    )
                  }
                >
                  {[0, 90, 180, 270].map((r) => (
                    <option key={r} value={r}>
                      {r}°
                    </option>
                  ))}
                </select>
              </label>
              <div className="row wrap">
                <button
                  className="secondary"
                  disabled={busy || index === 0}
                  aria-label={`Move page ${index + 1} up`}
                  onClick={() => move(index, -1)}
                >
                  Move up
                </button>
                <button
                  className="secondary"
                  disabled={busy || index === pages.length - 1}
                  aria-label={`Move page ${index + 1} down`}
                  onClick={() => move(index, 1)}
                >
                  Move down
                </button>
              </div>
            </div>
          </li>
        ))}
      </ol>
      {pending.some((p) => !documents.some((d) => d.id === p.id)) && (
        <label>
          Add a saved upload to this paper
          <select
            value=""
            disabled={busy}
            onChange={(e) => {
              const id = e.target.value;
              if (id)
                void perform(async () =>
                  onAdd(await api.json<PDFDocument>(`/documents/${id}`)),
                );
            }}
          >
            <option value="">
              Choose an unconfirmed upload from the same student
            </option>
            {pending
              .filter((p) => !documents.some((d) => d.id === p.id))
              .map((p) => (
                <option key={p.id} value={p.id}>
                  {p.page_count} pages · {p.id.slice(0, 8)}
                </option>
              ))}
          </select>
        </label>
      )}
      <p className="fine-print">
        Combine only uploads belonging to this student. Different students
        remain separate submissions.
      </p>
      <button
        disabled={busy || !pages.length}
        onClick={() =>
          void perform(async () =>
            onPrepared(
              await api.json<PDFDocument>(
                `/assignments/${assignmentId}/prepared-documents`,
                "POST",
                { idempotency_key: token, pages },
              ),
            ),
          )
        }
      >
        Apply layout and start fresh mapping
      </button>
    </section>
  );
}
