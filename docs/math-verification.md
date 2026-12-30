# Maths/statistics verification

Expand **Local maths check** under a numeric/math criterion. A check uses approved rules and proposes either that criterion's maximum, zero for a conclusive mismatch, or null for work needing review. Partial credit comes from separate criteria, such as formula/method, calculation and final value. Every new maths proposal requires human review before final instructor approval/export.

Math checks are saved inside the versioned rubric and pinned by its content hash. Approved rubrics stay locked; use a new draft to add/change checks. Existing rubrics without checks retain their previous grading path. No database schema migration is needed for this step: rubric/question rules and immutable attempt results already support JSON fields.

## Check types

- **Final numeric value** reads the explicit final number in the selected field and compares it with an approved value or the value of approved expressions. It does not grant method credit.
- **Approved expression form** matches the first expression against an explicitly accepted form, with approved inputs substituted. It verifies that configured form/substitution, independently of a claimed final result. Unlisted forms require review.
- **Expression and calculation chain** requires an accepted expression and a claimed final numeric result, then checks each explicit equality in the chain. A matching final result cannot hide an inconsistent intermediate equality.

An answer label selects an exact-case line, for example `SE = 4/sqrt(16) = 1`. Labels distinguish `n` from `N`. A label must appear once. Newlines/semicolons separate fields; duplicate fields, unreadable symbols, long/unparsed expressions and missing work remain unresolved. For method/calculation checks, set the label when the source line starts with one. An unlabeled arithmetic field can be `4/sqrt(16) = 1`; a value check can read the final explicit number of a single field.

The comparison is `abs(observed - expected) <= max(abs_tol, abs(expected) * rel_tol)`. Set leniency through these approved tolerances, accepted expression forms and permitted carried inputs. Required units are exact text. A missing required unit can fail its criterion; unexpected units or an unapproved conversion require review. Percentage scaling, unit conversion and general algebraic equivalence are not inferred. Numeric whole-answer rules that conflict with the question's numeric reference are rejected.

## Example: method credit with an incorrect result

A four-point mathematics question can use these two criteria:

```json
{
  "id": "SE_question",
  "type": "math",
  "prompt": "Find the standard error for SD=4 and n=16.",
  "reference_answer": "SE = 4/sqrt(16) = 1.",
  "max_points": "4",
  "criteria": [
    {
      "id": "method",
      "description": "Uses the approved standard-error expression",
      "max_points": "2",
      "increment": "0.5",
      "math_check": {
        "mode": "method",
        "answer_label": "SE",
        "expressions": ["s/sqrt(n)"],
        "inputs": [
          {"name": "s", "value": "4"},
          {"name": "n", "value": "16"}
        ]
      }
    },
    {
      "id": "result",
      "description": "Obtains the approved final value",
      "max_points": "2",
      "increment": "0.5",
      "math_check": {
        "mode": "value",
        "answer_label": "SE",
        "expected_value": "1",
        "abs_tol": "0.01"
      }
    }
  ]
}
```

`SE = 4/sqrt(16) = 2` proposes method 2 and result 0. `SE = sqrt(16)/4 = 1` proposes a matching result but leaves method unresolved unless that additional form is explicitly approved. Add a separate calculation criterion when arithmetic-chain credit is distinct from method and final-result credit.

## Follow-through

An approved input always has a name and correct reference value. It may additionally specify an earlier `question_id` and optional `answer_label`. Selecting that source in the editor adds the declared dependency and enables follow-through in the draft. Review and approve those rules before grading. Sources must be numeric/math questions in the approved dependency graph; cycles and incompatible source references are rejected.

For example, a criterion on Q2 may use:

```json
{
  "mode": "calculation",
  "answer_label": "total",
  "expressions": ["3*m"],
  "inputs": [
    {"name": "m", "value": "10", "question_id": "Q1", "answer_label": "mean"}
  ]
}
```

If the same student's Q1 explicitly says `mean = 12`, Q2's `total = 3*12 = 36` can satisfy this criterion under the approved follow-through rule. The report records the carried 12 and its exact Q1 source quote. A corrected Q2 answer using the official reference 10 remains acceptable independently of the earlier wrong/missing answer.

When the reference route cannot establish a pass, the carried route needs a unique, legible, explicitly reported earlier number from the same submission. Missing/ambiguous/illegible/crossed-out answers, unchecked/overlapping mappings and unclear or unit-bearing carried values go to review. The verifier does not use a previous awarded grade as the carried value. It captures all question-answer contexts before grading, so database insertion/grading order does not change dependency behavior. Dependency inputs are included in the math attempt's input hash.

## Supported arithmetic

The parser accepts bounded decimal/scientific numbers, approved variable names, parentheses, `+ - * /`, integer powers from −12 through 12, `sqrt`, `abs`, `sum`, `mean`, `variance_s`, `variance_p`, `stdev_s`, `stdev_p` and `sem`. The `_s` functions use sample variance; `_p` functions use population variance. `sem` uses sample SD divided by the square root of the sample count. Explicit alternative forms are allowed in the rubric.

Multiplication must be explicit. Unicode ×/÷/− and √ are supported while source quotes retain the original characters. Parenthesize radicands when following operations could change the root's scope. A final numeric claim must be a literal number; fractions or general symbolic results that cannot be verified by these checks remain in review.

Inputs are limited to 64 significant digits, magnitude exponents within ±100, 512 characters/256 tokens per expression, 16 nesting levels and at most 100 function arguments. Operations use a local Decimal context with 320-digit precision, independent of global process precision. Inexact arithmetic with zero approved tolerance remains unresolved. Intermediate results outside the verifier's numeric bounds are reviewed. No submitted Python/code is compiled or evaluated; only the listed arithmetic grammar is interpreted. General symbolic proofs, statistical distributions/inverse functions, diagrams and arbitrary mathematical notation remain outside this verifier.

## Model proposals, evidence and review

Fully configured checks run locally without provider calls, including in a paid-enabled run. Uncovered criteria remain unresolved offline. For dependency-free questions with approved prompt/reference context and clear source mapping, an explicitly authorized OpenAI run can propose the remaining criteria; configured local checks then cross-check its scores. An unsupported local check or a disagreement between model points and the deterministic check becomes null. The original provider proposal is retained separately and the existing provider ledger keeps its usage/cost record. Dependency groups with uncovered criteria remain in human review in this step.

Open a grading attempt in **Review & results** to see **Local maths verification**: outcome, observed/expected values, route, approved expression/inputs and exact original evidence. Follow-through additionally cites the earlier question. For model-assisted checks, **Original provider proposal before maths checks** preserves the earlier scores and reasons. Attempts and reports remain immutable; a human resolution creates a new decision with a reason/revision.

Confirmed handwritten text can use the same checks. Evidence retains the original PDF's hash/page/bounds and human transcription provenance; no fake embedded-text offsets are invented. Mapping/legibility flags still block verification of unclear sources. A passing numeric check verifies only its configured criterion; it is not a handwriting-accuracy or whole-answer proof.

## Validation status

Implementation tests use synthetic answers and mocked provider responses. The supplied handwritten paper/answer key remain local, Git-ignored and ungraded. Their overall lenient score of 93 has not been used to tune rules. A meaningful comparison still needs an approved rubric, total possible marks and explicit deductions/leniency decisions. No paid call was made for this step; live grading and vision remain disabled in the running app.
