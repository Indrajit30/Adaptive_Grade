# Professor PDF or text marking schemes

The guided rubric screen offers **Upload professor’s rubric** and **Write my own rubric**. Upload accepts PDF or UTF-8 TXT; pasted marking-scheme text is also stored as an unchanged text source. Both formats use the same conservative mark parser, private source/hash checks, editable draft, source-review acknowledgement and explicit **Confirm mark distribution** step. Text previews are reflowed; the original downloads as TXT. Unsupported/binary/oversized text is rejected. No paid request is made for local reading. Older detailed PDF behavior follows below.

# Marking-scheme PDF import

Open an assignment's **Marking rubric** tab and expand **Import marking-scheme PDF**. Upload a marking scheme, inspect its original pages and extracted text, then choose **Use suggestions in a new draft** or **Start a manual draft from this PDF**. No approved rubric is needed to import a marking scheme. Previous uploads can be reopened from the selector.

The upload and local suggestions use local text extraction and make no API calls. Local automatic drafting supports this format:

```text
Q1 (4 marks)
Correct method [2 marks]
Correct result [2 marks]
```

Every recognized question needs an explicit total and explicit criterion allocations whose sum matches that total. Question IDs must be unique. A missing/ambiguous allocation prevents automatic drafting of the entire scheme; the source remains available for manual entry. A total differing from the assignment is flagged and must be corrected before approval. Repeated page headings, complex tables and other formats may require manual entry. AI-assisted drafting can interpret other layouts using extracted text. OCR and interpretation of image-only content remain pending.

Suggestions copy criterion wording and preserve the whole question section as a reference answer. They leave question prompts empty and use `text` as an editable initial type. The `0.01` increment is a placeholder, not an inferred partial-credit policy. Check the actual question text, answer type, worked solution, criterion breakdown and permitted increments. Numeric expected values/tolerances and MCQ choices have form controls; dependencies, follow-through, alternative-method policies and source requirements remain editable in full JSON.

The question/criterion editor is alongside the PDF preview. Add/remove questions and criteria, change descriptions and points, and inspect the highlighted source lines. Editing the form resets the source-review acknowledgement. Review every original page, including images or annotations that extraction cannot interpret, then acknowledge the source review, save the draft, and approve it. The backend rejects approval while source review is pending even if its warning flag was manually removed. Assignment totals, policy conflicts and the usual rubric validators still apply.

The original PDF, extracted text and parser proposal are immutable. A rubric stores its source import ID, SHA-256 and question-level source offsets inside its versioned content. Suggestions cite exact original text; manual additions and edits represent human transcription and may not have line-level citations. Full JSON can adjust the citation ranges. The server checks source assignment/access/hash and citation page/offset bounds on create, edit and approval. Existing drafts cannot drop or replace their original source; create a new draft for another marking scheme. Approved versions stay locked.

Uploads use the existing bounded PDF worker, file-size/page/text/time limits, pixel-limited previews, MIME/magic checks, private storage and hash verification. Upload retries with the same key and identical PDF reuse the original import; another PDF with that key is rejected. Course/tenant permissions apply to upload, listing, source download, preview and draft creation. The source is never served from static assets. Migration `0005` adds the source table and immutability triggers without altering existing rubrics or grading history.

## AI-assisted drafting

After uploading a marking scheme, expand **AI-assisted draft**. Generation is disabled while the server remains offline. Implementing this feature did not authorize a paid test: only mocked HTTP responses were used. The prior one-call grading authorization does not extend to drafting calls.

When paid use is separately authorized, the existing OpenAI configuration switches and verified pricing entry must be enabled. An instructor chooses a request cap and acknowledges both paid use and permission to send the marking-scheme text. Caps cannot exceed the assignment/server request limit. Drafting and grading share the tenant monthly limit. A key alone is insufficient. See [OpenAI configuration](openai-grading.md).

Only extracted page text, extraction flags, neutral page IDs and the assignment maximum go into the request. PDF binaries, application/course titles, roster information and other submissions are excluded. Text in the document is untrusted data. The adapter uses the existing official SDK, strict [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs), no model tools, `store=false`, the default service tier, a bounded output and no automatic retries. Whole-input requests exceeding the text limit fail before dispatch; pages are not silently truncated. This remains text-only interpretation; it cannot read diagrams or handwriting.

Every question and criterion must cite a nonempty, exact quote with a unique occurrence on its claimed page. The server maps quotes to trusted original offsets and rejects fabricated/ambiguous quotes, unknown pages, duplicate IDs, incomplete page dispositions, invalid decimal allocations and extra fields. Citations and page coverage appear in the source panel. Exact quotes establish a source location, not semantic correctness; the instructor must still check each allocation and policy.

The model must return unknown maxima/increments/policies as null and describe gaps. Unfilled marks become empty editor fields, never invented zero-point allocations. Unspecified increments use an explicitly flagged `0.01` placeholder; unspecified policies/tolerances use conservative defaults with review items. Invalid sums, missing expected answers or invalid dependencies remain an editable proposal with a validation gap. A proposal may therefore need correction before it can be saved as a domain-valid rubric.

Choose **Use AI proposal in a new draft**, correct the fields, and fill **Resolution for G…** for every review item. Resolution reasons are versioned with the draft. Editing a reason or rubric form resets the original-source acknowledgement. After resolving gaps, review the source, save, and approve normally. Clearing warning flags cannot bypass the backend's resolution check. Existing rubric versions are not overwritten. The draft retains its AI request/source identity; use a new draft to change the originating proposal.

Requests and results are durable and completed records are immutable. **Saved AI requests** can reopen an existing proposal even with live mode disabled. **Refresh saved request** uses a read-only request. Repeating creation with the same key/options returns the existing request; changed options with that key are rejected. After a transport error, **Retrieve this request** reuses that key. **Prepare a new paid request** is an explicit separate attempt requiring new acknowledgements. Never use a new request merely to check whether the previous one completed.

Conservative reservations commit before dispatch. Returned usage yields a token-based cost estimate; invalid output or refusals still retain known costs. Timeouts, missing/inconsistent usage and uncertain failures retain the reservation instead of assuming zero cost. A completed validated proposal in the ledger remains retrievable as `RECOVERABLE` if the final application transaction fails, without another paid call. A process crash before ledger completion can remain `STARTED` with a hold; automatic recovery/reconciliation is not implemented. Reported costs are estimates rather than provider invoices.

Migration `0006` adds durable draft requests and extends the existing provider ledger with exactly one owner (grading run or rubric draft request), a one-call-per-draft constraint and immutable metadata/completed-record guards. Upgrading preserves existing grades, rubrics and cost history. As with earlier migrations, downgrading removes that feature's data and must not be used to undo an ordinary draft.
