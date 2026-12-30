# Handwritten grading upgrade: architecture audit

The supplied upgrade request is being applied incrementally to the existing application. Baseline: migration 0011; 483 backend tests (including PostgreSQL), 74 frontend tests previously passed. A fresh offline baseline is recorded privately under `.local/multimodal-baseline-*`.

## Confirmed behavior and failure points

| Area | Existing implementation | Verified limitation |
| --- | --- | --- |
| Upload/orchestration | `services/automatic_exams.py`, `models.AutomaticExam`, document routes, `recognition_worker.py`, `AutomaticExamUpload.tsx` | Automatically moves between stages, but still turns each main question into one text/status pair. |
| Recognition | `automatic_recognition.py`, `page_locator.py`, `transcriptions.py`, `RecognitionJob` / `TranscriptionRequest` | Mini/strong cascade locates main-question regions and reads them. One uncertain crop makes the main-question text ambiguous. |
| Images | `pdf_parser.py`, `pdf_worker.py`, `recognition_images.py`, original/crop File records | Bounded original rendering, normalized coordinates, mild comparison variant and basic quality flags already exist. No validated template registration, deskew or perspective correction. |
| Grading | `workflow.grade_submission`, `openai_grader.py`, deterministic/math graders | Ambiguous answer status takes a local unresolved branch before calling the text grader. Source flags can block otherwise readable criteria. |
| Diagnostic image grading | `image_trial_grader.py`, `exam_trial.py` | Original-image grading exists outside official attempts/decisions. Its wire schema lacks criterion-specific uncertainty and separate observations. |
| Cache | `reading_suggestions.py`, `answer_revisions.py`, `automatic_exams.reuse_saved_readings` | Same-document/rubric readings are reused, including uncertain readings. Reuse is not an independent validation or a reason to block visual evaluation. |
| Partial results | `domain/grading.py`, `Attempt`, `Decision`, `CriterionScore` | Nullable criterion points exist, but answer-level status validation and the question-level grading branch prevent useful partial visual results. No clearly labeled exam-level unresolved maximum. |
| Follow-through | `domain/rubric.py`, `math_verifier.py` | Approved dependencies and bounded local checks exist. Text-only LLM grading blocks dependencies; correction-triggered selective regrading is absent. |
| Review | `ReviewWorkspace.tsx`, `resolve_review` | Mainly asks for full criterion scores and a reason. Recognition correction and structural reassociation are not first-class actions. |
| Accounting | `structured_call.py`, `budget.py`, `cost_reports.py` | Durable calls, token-based cost estimates and unknown holds exist. Multi-image accounting, phase-specific visual attempts and human-review timing need extension. |

## Implementation decisions

Keep originals, pinned approved rubrics, immutable attempts/decisions, nullable unresolved marks, tenant/course access and final human approval. Add source-bound visual evidence and per-criterion observations/uncertainty, not fake transcription approvals. Keep text-only baseline and deterministic strategies independently selectable. Original image citations are model observations, not independently verified quotations. Use existing OpenAI integration only; no new student-data providers or code execution. Do not infer strictness beyond approved rubric policy.

Reprocessing must append history, preserve unrelated criteria and human corrections, and obey existing paper/workspace budgets. Independent verification should target meaningful disagreement, not every answer. Rendering/preprocessing and segmentation improvements must retain coordinate provenance; empirical accuracy and best-default selection require human-labeled evaluation data and separately budgeted live comparisons.

API reference checked: [image inputs](https://developers.openai.com/api/docs/guides/images-vision) and [structured output contracts](https://developers.openai.com/api/docs/guides/structured-outputs). Schema validity is not evidence that an image interpretation or a grade is correct.


## Implemented path (migration 0012)

1. Retain the original upload and pinned approved rubric. Render bounded original-image evidence at configurable 200–300 DPI (250 by default), with exact page/crop/hash provenance. Concurrent requests for the same crop reuse one immutable image record.
2. Locate question context automatically. Visual jobs can use layout-only recognition rather than requiring a successful transcription first. Keep older readings as optional, explicitly unverified supporting evidence.
3. Choose `text_only`, `direct_visual`, `ocr_assisted_visual` or `deterministic`. Visual proposals evaluate each approved criterion separately and retain observed writing, working, alternative readings, interpretation, citations and three uncertainty dimensions.
4. Validate bounds, evidence identity, status and configured local numerical/choice/math rules. Clear wrong answers remain wrong; unreadable or unprocessed criteria remain nullable. Return resolved subtotal, resolved maximum and unresolved maximum separately from the final total.
5. Target meaningful uncertain/conflicting criteria with expanded or full-page context and a bounded stronger-model verification. Reuse compatible successful results; uncertain cache entries can initiate escalation. Unknown paid outcomes retain accounting holds and are never blindly dispatched again on restart.
6. Ask for the smallest source correction: what was written or which page/part it belongs to. Save immutable observations and queue only affected criteria plus approved dependency closure. Preserve other marks and prior decisions. Human-entered numeric/choice observations can use local checks without another paid call.
7. Require final human approval. Image quotations and model agreement are not verified ground truth, and no heuristic confidence is represented as a calibrated probability.

Main additions: `providers/visual_grader.py`, `services/visual_sources.py`, `services/visual_grading.py`, `services/visual_regrading.py`, `frontend/src/VisualReview.tsx`, and migration `0012_multimodal_grading.py`. Existing orchestration, structured provider calls, local math checks, review and cost reports were extended. The optional `part_locator.py` supports the diagnostic printed-anchor comparison; it is not a trained detector or validated page registration system.

## Verification and limits

The automated suite uses synthetic documents and mocked inference, including missing OCR, independent partial resolution, wrong-but-readable values, invalid evidence, crossed-out choices, targeted fallback, corrected-source regrading, follow-through, cache reuse, budget stops, immutable history and concurrent worker/image-cache behavior. Browser checks block writes and paid actions. Typed grading remains covered by the existing suite.

Advanced orientation detection, deskew, perspective/shadow correction, template registration, specialized external OCR, scientific confidence calibration and a large adjudicated evaluation set remain open. Existing scan rotation/reordering, basic luminance/contrast signals, bounded rendering and an optional mild comparison variant are retained; they are not evidence of preprocessing accuracy improvements.

`python -m backend.app.evaluation` emits controlled A–E request plans and evaluates explicitly human-verified criterion labels. It reports coverage and scored-only agreement/error separately, with a complete-exam total error only when all criteria are resolved. CER/WER require supplied student-transcription gold; the answer key is not student-transcription gold. Unmeasured metrics remain absent or null. One paper and a reference total cannot establish criterion accuracy, incorrect automatic acceptance rate, review-time savings or a best production default.
