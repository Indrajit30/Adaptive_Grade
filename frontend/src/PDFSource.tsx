import { useEffect, useState, useRef } from "react";
import type {
  SourceReference,
  BoundingBox,
  Preparation,
  OriginalReference,
} from "./api";

export default function PDFSource({
  documentId,
  sourceKind = "pdf",
  preparation,
  originalReferences = [],
  references = [],
  initialPage = 1,
  pageCount,
  sourcePath,
  selection,
  onRegionChange,
}: {
  documentId: string;
  sourceKind?: string;
  preparation?: Preparation;
  originalReferences?: OriginalReference[];
  references?: SourceReference[];
  initialPage?: number;
  pageCount?: number;
  sourcePath?: string;
  selection?: BoundingBox | null;
  onRegionChange?: (bbox: BoundingBox) => void;
}) {
  const label =
    sourceKind === "text"
      ? "text"
      : sourceKind === "docx"
        ? "DOCX"
        : sourceKind === "image"
          ? "image"
          : "PDF";
  const sourceTitle = preparation
    ? "Prepared PDF"
    : sourceKind === "text"
      ? "Text preview"
      : sourceKind === "docx"
        ? "DOCX text preview"
        : `Original ${label}`;
  const [compare, setCompare] = useState(false);
  const start = useRef<[number, number] | null>(null);
  const [drag, setDrag] = useState<BoundingBox | null>(null);
  const selected = drag ?? selection;
  const path = sourcePath ?? `/documents/${documentId}`;
  const [page, setPage] = useState(initialPage);
  const origin = preparation?.pages[page - 1];
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    setPage(initialPage);
    setFailed(false);
    setDrag(null);
    start.current = null;
  }, [documentId, initialPage]);
  const imageBounds = (element: HTMLDivElement) => {
    const bounds = element.querySelector("img")?.getBoundingClientRect();
    return bounds?.width && bounds.height
      ? bounds
      : element.getBoundingClientRect();
  };
  const pages = pageCount
    ? Array.from({ length: pageCount }, (_, i) => i + 1)
    : [...new Set(references.map((r) => r.page))];
  return (
    <div>
      {pages.length > 1 && (
        <label>
          Evidence page
          <select
            value={page}
            onChange={(e) => {
              setPage(Number(e.target.value));
              setFailed(false);
            }}
          >
            {pages.map((p) => (
              <option key={p} value={p}>
                Page {p}
              </option>
            ))}
          </select>
        </label>
      )}
      <p className="fine-print">
        {sourceTitle} · {sourceKind === "docx" ? "reflowed page" : "page"}{" "}
        {page}
        {references.length ? " · Answer areas highlighted" : ""}
      </p>
      {failed ? (
        <p role="alert">
          Page preview could not be loaded. Download the original {label} to
          inspect it.
        </p>
      ) : (
        <div
          className={`pdf-preview${onRegionChange ? " region-selectable" : ""}`}
          onPointerDown={(e) => {
            if (!onRegionChange || e.button !== 0) return;
            const box = imageBounds(e.currentTarget);
            if (!box.width || !box.height) return;
            start.current = [
              Math.max(0, Math.min(1, (e.clientX - box.left) / box.width)),
              Math.max(0, Math.min(1, (e.clientY - box.top) / box.height)),
            ];
            e.currentTarget.setPointerCapture?.(e.pointerId);
            e.preventDefault();
          }}
          onPointerMove={(e) => {
            if (!start.current) return;
            const box = imageBounds(e.currentTarget);
            const x = Math.max(
              0,
              Math.min(1, (e.clientX - box.left) / box.width),
            );
            const y = Math.max(
              0,
              Math.min(1, (e.clientY - box.top) / box.height),
            );
            setDrag([
              Math.min(start.current[0], x),
              Math.min(start.current[1], y),
              Math.max(start.current[0], x),
              Math.max(start.current[1], y),
            ]);
          }}
          onPointerUp={(e) => {
            if (!start.current) return;
            const box = imageBounds(e.currentTarget);
            const x = Math.max(
                0,
                Math.min(1, (e.clientX - box.left) / box.width),
              ),
              y = Math.max(0, Math.min(1, (e.clientY - box.top) / box.height));
            const next: BoundingBox = [
              Math.min(start.current[0], x),
              Math.min(start.current[1], y),
              Math.max(start.current[0], x),
              Math.max(start.current[1], y),
            ];
            start.current = null;
            setDrag(null);
            e.currentTarget.releasePointerCapture?.(e.pointerId);
            if (next[2] - next[0] > 0.001 && next[3] - next[1] > 0.001)
              onRegionChange?.(next);
          }}
          onPointerCancel={() => {
            start.current = null;
            setDrag(null);
          }}
        >
          <img
            src={`/api/v1${path}/pages/${page}/preview`}
            alt={`${sourceTitle} page ${page}`}
            onError={() => setFailed(true)}
            draggable={false}
          />
          {selected && (
            <span
              className="region-selection"
              aria-hidden="true"
              style={{
                left: `${selected[0] * 100}%`,
                top: `${selected[1] * 100}%`,
                width: `${(selected[2] - selected[0]) * 100}%`,
                height: `${(selected[3] - selected[1]) * 100}%`,
              }}
            />
          )}
          {references
            .filter((r) => r.page === page && r.bbox)
            .map((r, i) => (
              <span
                key={i}
                className="source-highlight"
                aria-hidden="true"
                style={{
                  left: `${r.bbox![0] * 100}%`,
                  top: `${r.bbox![1] * 100}%`,
                  width: `${(r.bbox![2] - r.bbox![0]) * 100}%`,
                  height: `${(r.bbox![3] - r.bbox![1]) * 100}%`,
                }}
              />
            ))}
        </div>
      )}
      <a className="download-source" href={`/api/v1${path}/source`}>
        {preparation ? "Download prepared PDF" : `Download original ${label}`}
      </a>
      {sourceKind === "docx" && (
        <p className="fine-print">
          This text preview reflows paragraphs and simple tables. Compare it
          with the original Word file before approving marks; page numbers are
          preview pages.
        </p>
      )}
      {origin && (
        <div className="prepared-origin">
          <p className="fine-print">
            Prepared page {page} comes from original page {origin.page}, turned{" "}
            {origin.rotation}° clockwise.
          </p>
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={compare}
              onChange={(e) => setCompare(e.target.checked)}
            />
            Compare unchanged original
          </label>
          {compare && (
            <PDFSource
              documentId={origin.document_id}
              initialPage={origin.page}
              sourceKind={origin.mime.startsWith("image/") ? "image" : "pdf"}
              references={originalReferences
                .filter(
                  (r) =>
                    r.document_id === origin.document_id &&
                    r.page === origin.page,
                )
                .map((r) => ({ ...r, text_start: 0, text_end: 0 }))}
            />
          )}
        </div>
      )}
    </div>
  );
}
