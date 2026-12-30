# DOCX submissions

Choose **Submissions → PDF, image or DOCX** and upload one `.docx` containing typed paragraphs or simple tables. The original Word file stays private and unchanged. The app extracts text locally and renders a reflowed text preview for question mapping and evidence. Preview page numbers are not Word page numbers; compare the extracted text with the original document before confirming mappings or approving marks.

Every question and preview page still needs an explicit mapping/review decision. DOCX submissions always receive `DOCX_LAYOUT_REVIEW_REQUIRED`, including correct MCQ/numeric proposals, so an instructor must resolve the source-layout review before final approval/export. Synchronous and background offline grading use the same gates. Source evidence keeps the original DOCX file ID/hash, preview page, extracted-text offsets and matching preview regions. Missing/ambiguous work remains unresolved. Original downloads use the DOCX MIME and `.docx` extension. Review and read-only recovery screens show the text preview and original-download link.

## Supported content and conservative fallback

Supported content is typed paragraphs, visible hyperlink text, explicit line/page breaks, supported Unicode characters and simple unmerged tables. Table cells are separated with ` | ` and paragraphs within a cell with ` / ` in the text preview. These separators describe the reflowed preview; the original preserves the Word layout. No external hyperlink or other resource is fetched.

Images, drawings, embedded objects/macros, Word equation objects, tracked revisions, hidden/crossed-out text, superscript/subscript formatting, automatic numbering, merged/nested tables, content controls, fields and additional header/footer/note/comment content are rejected with a PDF-export message. Characters requiring unavailable glyphs or complex text shaping also require PDF export. This prevents silent omission of answer content. Unused Office styles/math settings are allowed; actually applied/inherited/default styles are checked for unsupported formatting. A text-only preview does not reproduce original fonts, tables, columns, emphasis or page layout.

For equations, handwritten pictures or complex formatting, export the Word document to PDF and use the existing PDF workflow. DOCX cannot be combined/rotated in scan preparation, and region transcription is disabled for DOCX previews. Multiple-photo/PDF preparation and PDF batch intake remain available independently. Marking-scheme import remains PDF-only.

## Local processing limits

The ZIP signature and declared DOCX MIME must agree. The worker then validates the complete package, main content type and office-document relationship, rather than treating every ZIP as Word. No archive path is extracted. Duplicate/path-traversal/symlink/encrypted members are rejected, as are DTD/entity declarations. All XML is parsed locally with bounded parts, nesting and element counts.

Limits include the existing uploaded-byte/page/text/time bounds, at most 1,000 ZIP members, 8 MiB per XML part and `DOCX_MAX_UNCOMPRESSED_BYTES` (32 MiB by default, configurable up to 64 MiB). Original settings in `.env` are unchanged. Rendering runs in the existing short-lived subprocess with a cleared environment and Linux memory/CPU limits. This local prototype is not a hardened document sandbox.

No schema migration, office application, package dependency or paid call is required. The bundled rendering font and locked library version provide the preview; complex glyph/layout cases fall back to PDF. Original DOCX records, mappings, history and referenced files are included by the existing backup/recovery workflow. Schema head stays 0009.

Synthetic validation covers original/download integrity, Unicode, tables, wrapping/page breaks, malformed/unsafe packages, unsupported content/styles, tenant isolation, replays, mandatory mapping/layout review, transcription/preparation rejection, offline grading, instructor review, approved CSV and backup/restore parity. A PostgreSQL integration case exercises the saved DOCX workflow. A DOCX generated in memory by macOS's native converter also passed local extraction. Real-paper grading accuracy is documented separately in the acceptance results and is not inferred from synthetic tests.
