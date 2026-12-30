# Recognition preparation and evaluation

A scanned PDF can contain readable handwriting without embedded text. Clean extraction is a routing signal, not proof that handwritten answers were recognized. The main automatic workflow uses original-image evidence and a bounded model cascade; manual mapping and region transcription remain development/API fallbacks.

The local recognition CLI supports source-hash-bound region plans, bounded 300-DPI rendering, unchanged-color and mild grayscale/gamma comparison variants, pixel/dimension limits, duplicate-render checks and explicit unprocessed regions. It does not read an answer key, grade, approve mappings or call a paid provider.

```sh
uv run python -m backend.app.recognition_cli prepare \
  /path/to/exam.pdf --plan /path/to/regions.json --output .local/recognition/run-1
```

A plan contains the exact PDF's SHA-256 and region entries:

```json
{
  "source_sha256": "<64-character SHA-256>",
  "expected_page_count": 2,
  "regions": [{
    "id": "q1-part-a", "question_id": "Q1", "part": "a", "answer_type": "written",
    "page": 1, "bbox": [0.08, 0.34, 0.98, 0.48]
  }]
}
```

Coordinates illustrate the schema only; they are not universal boundaries. Multiple regions/pages may belong to one question. A new output directory is required per experiment; originals remain unchanged. Generated images, crops and manifests may contain private student work and must remain outside version control.

A saved transcription request can be attached without another provider dispatch:

```sh
uv run python -m backend.app.recognition_cli attach \
  .local/recognition/run-1 --region q1-part-a --request /private/saved-request.json
```

The request envelope includes the source hash and saved request response. Optional `--truth /private/verified-transcription.json` computes literal character/word errors against independently reviewed, source-matched text. These metrics do not measure grading agreement. Missing references or unprocessed regions stay explicit.

Future evaluation should measure circled-choice, mathematical-symbol and numerical reading separately from ordinary text, using held-out human-reviewed work. Track mapping coverage, grading agreement by criterion, intervention rate, costs and timing. Similar overall totals and completed API requests do not demonstrate acceptable accuracy.

Automatic template registration, deskew/perspective/shadow correction and calibrated confidence remain unvalidated. Fixed coordinates must not be copied between different scans without alignment checks. See [automatic grading](automatic-grading.md) for the current main workflow.
