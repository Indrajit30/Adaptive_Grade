# Instructor workspace

Current main UI: **Courses → Assignments / Exams → Rubric → Paper → Results**.

The sidebar starts with courses and **Add a course**. Selecting a course shows separate **Assignments** and **Exams** lists, with an add button for each. **All courses** returns to the course list. Each course, assignment and exam has a **•••** menu for Rename and Delete. Delete opens a confirmation dialog; Cancel and Escape make no deletion request. Confirmed removal hides the assessment and its papers (or a course and all its assessments) while retaining grading, source and cost history. Reading/grading must finish before removal. Instructor access and revision checks apply on the server.

Opening a new assessment starts with **Total marks**, then a rubric choice: **Upload a PDF** or **Paste rubric**. Include question numbers, expected answers and mark allocations. **Save rubric and continue** uses local extraction and checks the rubric total against the declared maximum. A mismatch stops setup with an explanation. A saved rubric is reused across student papers; total marks cannot change after rubric approval or submissions. Creating an assessment uses a provisional internal maximum, but new-assessment setup requires an explicit total before a rubric can be saved or grading started.

Next choose **Handwritten** or **Typed text** using selectable cards. Before grading, choose **Normal** (default, stated rubric allocations) or **Lenient** (proportionate evidence-grounded partial credit for sensible methods, notation/arithmetic slips and demonstrated understanding). The profile is frozen on each job/run and appears with its results; it never invents missing/unreadable work or changes criterion maxima/increments. Handwritten papers accept PDF. Typed answers offer PDF or **Paste answers**. Pasted answers use a bounded UTF-8 source and local text mapping; put the rubric question numbers above answers for a multi-question paper. Single-question answers need no heading. A typed PDF uses extracted text when safely readable and the existing visual route otherwise. Handwritten PDFs use the existing image grading workflow. Grading proceeds automatically with the pinned model cascade, original evidence, nullable unresolved marks and budget ledger intact. New PDF jobs assume question order: a missing repeated number alone does not make a continuation page uncertain when its previous question and visible part anchor agree. Conflicting printed numbering or unreadable/cut-off context still escalates. Terra checks deductions; Sol is reserved for mark-changing disagreement or remaining reading/structure uncertainty. Resolved student contradictions retain their scored explanation/recheck flag without automatically invoking Sol. Genuine policy gaps remain for instructor clarification. Explicit follow-through between subparts is separated from cross-question dependencies, avoiding the old imported-default conflict.

Upload/setup buttons show their current action and a spinner. Active saved jobs show written progress and a spinner, respecting reduced-motion preferences. Merely opening a course, changing an input choice or viewing results makes no paid request. **Grade exam / Grade assignment** authorizes processing within the existing per-paper/workspace limits. Costs remain visible during testing. New jobs open their results when ready; old saved jobs never restart automatically.

The grading/results layout is unchanged in this pass: totals, per-question marks, cost by model, free saved breakdowns and optional post-result Recheck remain. Final official release is still separate and never automatic. Workspace tools remain secondary inside a course; recovery permissions continue to be enforced by the server.

Migration **0014** adds frozen automatic-job grading options and immutable paper-archive markers. Archived baseline papers leave active lists, direct paper/document access and cross-upload reading reuse; their saved source/grade/billing history and private comparison exports remain.

Migration **0013** adds assessment categories, edit revisions and removal timestamps. Existing titles clearly identifying exams are categorized as exams during upgrade. The active workspace was privately backed up before migration and its grading/cost snapshot checked unchanged.

## Earlier manual/API reference

The procedures below describe earlier developer/manual screens. They are not mandatory steps in the current UI.

Choose or add a course, then **Start an assignment / exam**. The new-assignment control sits above the saved assignment list. Setup/test assignments are not prerequisites. The three original setup assignments have been archived at the user’s request and are hidden from the normal assignment list; their files, drafts, grades and cost history remain preserved. New assignments appear normally. Archived records remain available to authorized inspection with `GET /api/v1/assignments?course_id=…&include_archived=true`. Running the seed again does not unarchive them.

Assignments open at the relevant step: an unconfirmed marking scheme opens **Rubric**, confirmed schemes open **Submissions**, and completed papers open **Review & results**. The separate Overview/Your grading workflow/Papers to pick up panels were removed. The remaining tabs are accessible shortcuts; rubric confirmation still gates submissions.

## 1. Confirm the rubric

Choose **Upload professor’s rubric** (PDF, UTF-8 text file or pasted text) or **Write my own rubric**. The upload shows a compact suggested distribution with question totals and part counts. Its mark comparison uses the assignment maximum, separately from the spending limit; unequal totals show a clear warning. The review button opens an unsaved editable copy and does not approve or save it. Choose **Review and edit rubric**, then read the source alongside the editable question/criterion marks. The saved exam answer key is available through the uploaded-source selector on the validation assignment. Its wrapped mark annotations now read as five 20-mark questions, totalling 100. Older uploads receive an updated local reading without rewriting their saved import or existing rubric versions. Genuinely missing, ambiguous or contradictory allocations still require manual entry; incomplete sections never silently become a partial rubric.

Save the draft, check the original source when one is attached, and choose **Confirm mark distribution**. Successful confirmation automatically opens Submissions. Approved versions remain immutable; a change creates another draft. Version history and technical/import test tools remain available as secondary options rather than the main setup path. Reading a PDF/text source is local and free of provider requests; assisted drafting remains an optional separately authorized capability.

## 2. Add and grade papers

The initial choices are **Paste Answers**, **PDF, image or DOCX**, and **Multiple PDFs**. The input form opens after choosing a method. Empty grading/history controls are hidden. Numeric/math rules, original-page checks, per-question mappings and human-verified transcription retain their existing checks. Rotate/reorder controls are optional for one source and open for combined photos.

For a scan with saved AI readings, draft text appears beside its questions. Use its **Review … reading** button to check the original page/crop and confirm the transcription. An identical re-upload can offer **Open existing readings**; this opens the previous unconfirmed upload without another AI call. New scans still need explicit region-based reading; uploading alone does not start whole-paper OCR.

Saved papers appear in **Student papers**. Search by student label and filter status. Blue marks papers ready to grade, purple shows work in progress, amber shows review/approval needed, green indicates approved/exported work and red indicates retry needed. Every color has a written status. Select compatible papers and start grading. Grading options, paid-consent controls and test tools are secondary disclosures; paid permissions remain explicit and never inferred from navigation.

Current progress uses ordinary language: waiting, grading, ready to review, stopped or needs another try. Retry/cancel/history remain available. When a grading session started here completes successfully, its first result opens automatically. Browsing older completed sessions does not unexpectedly navigate away. Failed or partial sessions stay available for retry; saved successes remain intact.

## 3. Review and release

Review & results retains its original layout. Compare evidence and proposed marks, resolve flagged criteria with a reason, and approve final grades. Previous/next navigation and approved-only CSV exports retain their existing rules. A complete grading session does not mean the marks are approved; all papers in the selected session must be approved before export.

## Workspace tools and limits

**Workspace tools → Backups & recovery** creates safety copies and inspects/restores separate copies without overwriting the active workspace. These tools remain available but do not interrupt normal grading. Read-only recovery inspection still blocks edits on the server.

Practice mode is explicitly labeled: written-answer marks are simulated examples, while configured local checks remain available. No AI switch, pricing, inference behavior, source/history guard or release policy changed during this UI pass. Arrow/Home/End navigation skips unavailable tabs; the skip link and narrow-screen layouts remain supported.
