import type { Criterion, MathCheck, Question } from "./api";

export default function MathRuleEditor({
  question,
  criterion,
  questions,
  disabled,
  onChange,
}: {
  question: Question;
  criterion: Criterion;
  questions: Question[];
  disabled: boolean;
  onChange: (check: MathCheck | null) => void;
}) {
  const rule = criterion.math_check;
  const label = `${question.id} ${criterion.id}`;
  const update = (patch: Partial<MathCheck>) => {
    if (rule) onChange({ ...rule, ...patch });
  };
  return (
    <details>
      <summary>Local maths check</summary>
      <label>
        <input
          type="checkbox"
          aria-label={`${label} enable maths check`}
          disabled={disabled}
          checked={!!rule}
          onChange={(e) =>
            onChange(
              e.target.checked
                ? {
                    mode: "value",
                    expected_value: "",
                    answer_label: null,
                    expressions: [],
                    inputs: [],
                    abs_tol: "0",
                    rel_tol: "0",
                    units: null,
                  }
                : null,
            )
          }
        />
        Use an approved check for this criterion
      </label>
      {rule && (
        <>
          <p>
            Each check proposes all or none of this criterion’s points. Split
            method, calculation and final-result credit into separate criteria.
            Unsupported work stays in review.
          </p>
          <label>
            Check type
            <select
              aria-label={`${label} check type`}
              value={rule.mode}
              disabled={disabled}
              onChange={(e) => {
                const mode = e.target.value as MathCheck["mode"];
                update({
                  mode,
                  expected_value:
                    mode === "value" && !rule.expressions.length ? "" : null,
                  expressions:
                    mode !== "value" && !rule.expressions.length
                      ? [""]
                      : rule.expressions,
                  units: mode === "method" ? null : rule.units,
                });
              }}
            >
              <option value="value">Final numeric value</option>
              <option value="method">Approved expression form</option>
              <option value="calculation">
                Expression and calculation chain
              </option>
            </select>
          </label>
          <label>
            Answer line label (optional, exact case)
            <input
              aria-label={`${label} answer label`}
              value={rule.answer_label ?? ""}
              disabled={disabled}
              maxLength={32}
              placeholder="e.g. SE"
              onChange={(e) => update({ answer_label: e.target.value || null })}
            />
          </label>
          <p className="fine-print">
            A label selects a unique line such as SE = 4/sqrt(16) = 1. Leave it
            empty only for a single answer field. The final value must be an
            explicit number.
          </p>
          {rule.mode === "value" && (
            <label>
              <input
                type="checkbox"
                aria-label={`${label} compute expected value`}
                checked={!!rule.expressions.length}
                disabled={disabled}
                onChange={(e) =>
                  update({
                    expressions: e.target.checked ? [""] : [],
                    expected_value: e.target.checked ? null : "",
                    inputs: [],
                  })
                }
              />
              Compute the expected value from approved expressions
            </label>
          )}
          {rule.mode === "value" && !rule.expressions.length ? (
            <label>
              Expected value
              <input
                aria-label={`${label} expected value`}
                value={rule.expected_value ?? ""}
                disabled={disabled}
                onChange={(e) => update({ expected_value: e.target.value })}
              />
            </label>
          ) : (
            <>
              <label>
                Accepted expressions (one per line)
                <textarea
                  aria-label={`${label} accepted expressions`}
                  rows={3}
                  disabled={disabled}
                  value={rule.expressions.join("\n")}
                  onChange={(e) =>
                    update({ expressions: e.target.value.split("\n") })
                  }
                />
              </label>
              <p className="fine-print">
                Use explicit multiplication and parentheses. Supports +, −, *,
                /, integer powers (−12…12), sqrt, abs, sum, mean,
                variance_s/variance_p, stdev_s/stdev_p and sem. Unlisted forms
                require review.
              </p>
              {rule.inputs.map((input, index) => (
                <fieldset key={index} disabled={disabled}>
                  <legend>Approved input {index + 1}</legend>
                  <label>
                    Input name
                    <input
                      aria-label={`${label} input ${index + 1} name`}
                      value={input.name}
                      onChange={(e) =>
                        update({
                          inputs: rule.inputs.map((item, i) =>
                            i === index
                              ? { ...item, name: e.target.value }
                              : item,
                          ),
                        })
                      }
                    />
                  </label>
                  <label>
                    Reference value
                    <input
                      aria-label={`${label} input ${index + 1} reference value`}
                      value={input.value}
                      onChange={(e) =>
                        update({
                          inputs: rule.inputs.map((item, i) =>
                            i === index
                              ? { ...item, value: e.target.value }
                              : item,
                          ),
                        })
                      }
                    />
                  </label>
                  <label>
                    Source
                    <select
                      aria-label={`${label} input ${index + 1} source`}
                      value={input.question_id ?? ""}
                      onChange={(e) =>
                        update({
                          inputs: rule.inputs.map((item, i) =>
                            i === index
                              ? {
                                  ...item,
                                  question_id: e.target.value || null,
                                  answer_label: null,
                                }
                              : item,
                          ),
                        })
                      }
                    >
                      <option value="">Approved constant</option>
                      {questions
                        .filter(
                          (q) =>
                            q.id !== question.id &&
                            ["numeric", "math"].includes(q.type),
                        )
                        .map((q) => (
                          <option key={q.id} value={q.id}>
                            Allow carried value from {q.id}
                          </option>
                        ))}
                    </select>
                  </label>
                  {input.question_id && (
                    <>
                      <label>
                        Earlier answer line label (optional)
                        <input
                          aria-label={`${label} input ${index + 1} earlier label`}
                          value={input.answer_label ?? ""}
                          onChange={(e) =>
                            update({
                              inputs: rule.inputs.map((item, i) =>
                                i === index
                                  ? {
                                      ...item,
                                      answer_label: e.target.value || null,
                                    }
                                  : item,
                              ),
                            })
                          }
                        />
                      </label>
                      <p className="fine-print">
                        The correct reference route stays accepted. A clearly
                        reported earlier value is an additional route under the
                        approved follow-through policy.
                      </p>
                    </>
                  )}
                  <button
                    className="text-button"
                    onClick={() =>
                      update({
                        inputs: rule.inputs.filter((_, i) => i !== index),
                      })
                    }
                  >
                    Remove input {index + 1}
                  </button>
                </fieldset>
              ))}
              <button
                className="secondary"
                disabled={disabled}
                onClick={() =>
                  update({
                    inputs: [
                      ...rule.inputs,
                      {
                        name: "",
                        value: "",
                        question_id: null,
                        answer_label: null,
                      },
                    ],
                  })
                }
              >
                Add approved input
              </button>
            </>
          )}
          {rule.mode !== "method" && (
            <>
              <label>
                Absolute tolerance
                <input
                  aria-label={`${label} absolute tolerance`}
                  disabled={disabled}
                  value={rule.abs_tol}
                  onChange={(e) => update({ abs_tol: e.target.value })}
                />
              </label>
              <label>
                Relative tolerance
                <input
                  aria-label={`${label} relative tolerance`}
                  disabled={disabled}
                  value={rule.rel_tol}
                  onChange={(e) => update({ rel_tol: e.target.value })}
                />
              </label>
              <label>
                Required units (optional, exact text)
                <input
                  aria-label={`${label} required units`}
                  disabled={disabled}
                  value={rule.units ?? ""}
                  maxLength={24}
                  onChange={(e) => update({ units: e.target.value || null })}
                />
              </label>
            </>
          )}
        </>
      )}
    </details>
  );
}
