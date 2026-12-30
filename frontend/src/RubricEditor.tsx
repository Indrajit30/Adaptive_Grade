import { useEffect, useState } from "react";
import { api } from "./api";
import type { Detail, Rubric, Question } from "./api";
import MathRuleEditor from "./MathRuleEditor";
import RubricAIReview from "./RubricAIReview";
import RubricPDFImport from "./RubricPDFImport";

interface Props {
  detail: Detail;
  sample: Rubric;
  busy: boolean;
  perform: (task: () => Promise<void>) => Promise<void>;
  refresh: () => Promise<void>;
  onConfirmed?: () => void;
}

export default function RubricEditor({
  detail,
  sample,
  busy,
  perform,
  refresh,
  onConfirmed,
}: Props) {
  const [entryMode, setEntryMode] = useState(
    detail.rubrics.length ? "edit" : "choose",
  );
  const [versionId, setVersionId] = useState(detail.rubrics[0]?.id ?? "");
  const version =
    versionId === "new"
      ? undefined
      : (detail.rubrics.find((v) => v.id === versionId) ?? detail.rubrics[0]);
  const [text, setText] = useState("");
  const [editingJson, setEditingJson] = useState(false);
  useEffect(() => {
    setVersionId(detail.rubrics[0]?.id ?? "");
  }, [detail.id, detail.rubrics[0]?.id]);
  useEffect(() => {
    if (versionId !== "new")
      setText(
        JSON.stringify(
          version?.rubric ?? { max_points: "0", questions: [] },
          null,
          2,
        ),
      );
  }, [version?.id, version?.revision, versionId]);
  const locked = version?.state === "APPROVED";
  let rubric: Rubric | null = null;
  try {
    const parsed = JSON.parse(text);
    if (Array.isArray(parsed.questions)) rubric = parsed;
  } catch {
    /* Show editable JSON until valid. */
  }
  const dirty = !!version && text !== JSON.stringify(version.rubric, null, 2);

  const replaceQuestions = (questions: Question[]) => {
    if (!rubric) return;
    const next = structuredClone(rubric);
    next.questions = questions.map((q) => ({
      ...q,
      max_points: q.criteria
        .reduce((sum, c) => sum + Number(c.max_points), 0)
        .toFixed(2),
    }));
    next.max_points = next.questions
      .reduce((sum, q) => sum + Number(q.max_points), 0)
      .toFixed(2);
    if (next.source) {
      next.source.reviewed = false;
      next.source.references = next.source.references.filter((r) =>
        questions.some((q) => q.id === r.question_id),
      );
      next.unresolved_flags = [
        ...new Set([
          ...(next.unresolved_flags ?? []),
          "SOURCE_REVIEW_REQUIRED",
        ]),
      ];
    }
    setText(JSON.stringify(next, null, 2));
  };
  const editQuestion = (index: number, edit: (q: Question) => void) => {
    if (!rubric) return;
    const questions = structuredClone(rubric.questions);
    edit(questions[index]);
    replaceQuestions(questions);
  };

  const updateCriterion = (qi: number, ci: number, points: string) => {
    if (!rubric) return;
    editQuestion(qi, (q) => {
      q.criteria[ci].max_points = points;
    });
  };
  const updateQuestion = (
    index: number,
    field: "prompt" | "reference_answer",
    value: string,
  ) => {
    editQuestion(index, (q) => {
      q[field] = value;
    });
  };

  return (
    <section>
      <div className="section-heading">
        <div>
          <h2>Marking rubric</h2>
          <p className="muted">
            Confirm criteria and points before grading. Approved versions stay
            locked.
          </p>
        </div>
        {(detail.rubrics.length > 1 ||
          (versionId === "new" && detail.rubrics.length > 0)) && (
          <select
            aria-label="Rubric version"
            value={versionId === "new" ? "new" : (version?.id ?? "")}
            onChange={(e) => setVersionId(e.target.value)}
            disabled={busy}
          >
            {versionId === "new" && (
              <option value="new">New imported draft</option>
            )}
            {!detail.rubrics.length && <option value="">New draft</option>}
            {detail.rubrics.map((v) => (
              <option key={v.id} value={v.id}>
                Version {v.version_no} · {v.state.toLowerCase()}
              </option>
            ))}
          </select>
        )}
      </div>
      {locked && (
        <div className="alert success">
          Version {version.version_no} is approved. Create a new draft to make
          changes.
        </div>
      )}
      <div
        className="rubric-entry input-methods"
        aria-label="Choose a rubric source"
      >
        <button
          className="secondary"
          disabled={busy}
          aria-pressed={entryMode === "upload"}
          onClick={() => setEntryMode("upload")}
        >
          <strong>Upload professor’s rubric</strong>
          <span>Use a PDF, text file, or pasted marking scheme.</span>
        </button>
        <button
          className="secondary"
          disabled={busy}
          onClick={() => {
            setVersionId("new");
            setText(
              JSON.stringify({ max_points: "0", questions: [] }, null, 2),
            );
            setEntryMode("edit");
          }}
        >
          <strong>Write my own rubric</strong>
          <span>Add questions and decide how marks are distributed.</span>
        </button>
      </div>
      {entryMode === "upload" && (
        <div className="card">
          <RubricPDFImport
            assignmentId={detail.id}
            sourceId={rubric?.source?.document_id}
            aiRequestId={rubric?.source?.ai_request_id}
            assignmentBudget={detail.budget_limit_usd}
            assignmentMax={detail.max_points}
            busy={busy}
            perform={perform}
            expanded
            onDraft={(draft) => {
              setVersionId("new");
              setText(JSON.stringify(draft, null, 2));
              setEntryMode("edit");
            }}
          />
        </div>
      )}
      {entryMode === "edit" && (
        <>
          <div
            className={`rubric-layout${rubric?.source ? " rubric-source-layout" : ""}`}
          >
            <div className="card">
              {rubric ? (
                <>
                  {rubric.questions.length === 0 && (
                    <div className="empty small rubric-start">
                      <h3>Start with your marking scheme</h3>
                      <p>
                        Add your first question below, then enter its marking
                        criteria.
                      </p>
                    </div>
                  )}
                  <table>
                    <thead>
                      <tr>
                        <th>Question / criterion</th>
                        <th>Points</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rubric.questions.map((q, qi) => (
                        <tr key={qi}>
                          <td>
                            <label>
                              Question ID
                              <input
                                aria-label={`Question ${qi + 1} ID`}
                                value={q.id}
                                disabled={locked || busy}
                                onChange={(e) =>
                                  editQuestion(qi, (item) => {
                                    item.id = e.target.value;
                                  })
                                }
                              />
                            </label>
                            <label>
                              Answer type
                              <select
                                aria-label={`${q.id} answer type`}
                                value={q.type}
                                disabled={locked || busy}
                                onChange={(e) =>
                                  editQuestion(qi, (item) => {
                                    item.type = e.target.value;
                                  })
                                }
                              >
                                {["text", "math", "numeric", "mcq"].map(
                                  (type) => (
                                    <option key={type} value={type}>
                                      {
                                        (
                                          {
                                            text: "Written answer",
                                            numeric: "Numerical answer",
                                            math: "Maths / statistics",
                                            mcq: "Multiple choice",
                                          } as Record<string, string>
                                        )[type]
                                      }
                                    </option>
                                  ),
                                )}
                              </select>
                            </label>
                            {q.type === "mcq" && (
                              <label>
                                Expected choice
                                <input
                                  value={q.expected?.choice ?? ""}
                                  disabled={locked || busy}
                                  onChange={(e) =>
                                    editQuestion(qi, (item) => {
                                      item.expected = {
                                        ...item.expected,
                                        choice: e.target.value,
                                      };
                                    })
                                  }
                                />
                              </label>
                            )}
                            {q.type === "numeric" && (
                              <>
                                <label>
                                  Expected numeric value
                                  <input
                                    value={q.expected?.value ?? ""}
                                    disabled={locked || busy}
                                    onChange={(e) =>
                                      editQuestion(qi, (item) => {
                                        item.expected = {
                                          ...item.expected,
                                          value: e.target.value,
                                        };
                                      })
                                    }
                                  />
                                </label>
                                <label>
                                  Absolute tolerance
                                  <input
                                    value={q.expected?.abs_tol ?? "0"}
                                    disabled={locked || busy}
                                    onChange={(e) =>
                                      editQuestion(qi, (item) => {
                                        item.expected = {
                                          ...item.expected,
                                          abs_tol: e.target.value,
                                        };
                                      })
                                    }
                                  />
                                </label>
                                <label>
                                  Relative tolerance
                                  <input
                                    value={q.expected?.rel_tol ?? "0"}
                                    disabled={locked || busy}
                                    onChange={(e) =>
                                      editQuestion(qi, (item) => {
                                        item.expected = {
                                          ...item.expected,
                                          rel_tol: e.target.value,
                                        };
                                      })
                                    }
                                  />
                                </label>
                              </>
                            )}
                            {detail.math_verification_supported &&
                              ["numeric", "math"].includes(q.type) && (
                                <details>
                                  <summary>
                                    Maths policy and dependencies
                                  </summary>
                                  {(
                                    [
                                      "show_work",
                                      "follow_through",
                                      "alternative_methods",
                                      "require_units",
                                    ] as const
                                  ).map((name) => (
                                    <label key={name}>
                                      <input
                                        type="checkbox"
                                        aria-label={`${q.id} ${name.replaceAll("_", " ")}`}
                                        disabled={locked || busy}
                                        checked={q.policy?.[name] ?? false}
                                        onChange={(e) =>
                                          editQuestion(qi, (item) => {
                                            item.policy = {
                                              show_work: false,
                                              follow_through: false,
                                              alternative_methods: false,
                                              require_units: false,
                                              ...item.policy,
                                              [name]: e.target.checked,
                                            };
                                          })
                                        }
                                      />
                                      {name.replaceAll("_", " ")}
                                    </label>
                                  ))}
                                  <p>Earlier questions</p>
                                  {rubric!.questions
                                    .filter((source) => source.id !== q.id)
                                    .map((source) => (
                                      <label key={source.id}>
                                        <input
                                          type="checkbox"
                                          aria-label={`${q.id} depends on ${source.id}`}
                                          disabled={locked || busy}
                                          checked={
                                            q.depends_on?.includes(source.id) ??
                                            false
                                          }
                                          onChange={(e) =>
                                            editQuestion(qi, (item) => {
                                              item.depends_on = e.target.checked
                                                ? [
                                                    ...new Set([
                                                      ...(item.depends_on ??
                                                        []),
                                                      source.id,
                                                    ]),
                                                  ]
                                                : (
                                                    item.depends_on ?? []
                                                  ).filter(
                                                    (id) => id !== source.id,
                                                  );
                                            })
                                          }
                                        />
                                        {source.id}
                                      </label>
                                    ))}
                                </details>
                              )}
                            <label>
                              Question text
                              <textarea
                                aria-label={`${q.id} question text`}
                                rows={2}
                                maxLength={20000}
                                value={q.prompt ?? ""}
                                disabled={locked || busy}
                                onChange={(e) =>
                                  updateQuestion(qi, "prompt", e.target.value)
                                }
                              />
                            </label>
                            <label>
                              Reference answer / worked solution
                              <textarea
                                aria-label={`${q.id} reference answer`}
                                rows={3}
                                maxLength={20000}
                                value={q.reference_answer ?? ""}
                                disabled={locked || busy}
                                onChange={(e) =>
                                  updateQuestion(
                                    qi,
                                    "reference_answer",
                                    e.target.value,
                                  )
                                }
                              />
                            </label>
                            {q.criteria.map((c, ci) => (
                              <div
                                className="criterion-label criterion-editor"
                                key={`${ci}-${c.id}`}
                              >
                                <span>Criterion {c.id}</span>
                                <input
                                  aria-label={`${q.id} ${c.id} description`}
                                  value={c.description}
                                  disabled={locked || busy}
                                  onChange={(e) =>
                                    editQuestion(qi, (item) => {
                                      item.criteria[ci].description =
                                        e.target.value;
                                    })
                                  }
                                />
                                Maximum points
                                <input
                                  aria-label={`${q.id} ${c.id} maximum points`}
                                  type="number"
                                  min="0.01"
                                  step="0.01"
                                  value={c.max_points}
                                  disabled={locked || busy}
                                  onChange={(e) =>
                                    updateCriterion(qi, ci, e.target.value)
                                  }
                                />
                                Allowed increment
                                <input
                                  aria-label={`${q.id} ${c.id} increment`}
                                  type="number"
                                  min="0.01"
                                  step="0.01"
                                  value={c.increment ?? "0.5"}
                                  disabled={locked || busy}
                                  onChange={(e) =>
                                    editQuestion(qi, (item) => {
                                      item.criteria[ci].increment =
                                        e.target.value;
                                    })
                                  }
                                />
                                {detail.math_verification_supported &&
                                  ["numeric", "math"].includes(q.type) && (
                                    <MathRuleEditor
                                      question={q}
                                      criterion={c}
                                      questions={rubric!.questions}
                                      disabled={locked || busy}
                                      onChange={(rule) =>
                                        editQuestion(qi, (item) => {
                                          item.criteria[ci].math_check = rule;
                                          const sources =
                                            rule?.inputs.flatMap((input) =>
                                              input.question_id
                                                ? [input.question_id]
                                                : [],
                                            ) ?? [];
                                          if (sources.length) {
                                            item.depends_on = [
                                              ...new Set([
                                                ...(item.depends_on ?? []),
                                                ...sources,
                                              ]),
                                            ];
                                            item.policy = {
                                              show_work: false,
                                              alternative_methods: false,
                                              require_units: false,
                                              ...item.policy,
                                              follow_through: true,
                                            };
                                          }
                                        })
                                      }
                                    />
                                  )}
                                <button
                                  type="button"
                                  className="text-button"
                                  disabled={locked || busy}
                                  onClick={() =>
                                    editQuestion(qi, (item) => {
                                      item.criteria.splice(ci, 1);
                                    })
                                  }
                                >
                                  Remove criterion {c.id}
                                </button>
                              </div>
                            ))}
                            <button
                              className="secondary"
                              disabled={locked || busy}
                              onClick={() =>
                                editQuestion(qi, (item) => {
                                  let id = 1;
                                  while (
                                    item.criteria.some((c) => c.id === `c${id}`)
                                  )
                                    id++;
                                  item.criteria.push({
                                    id: `c${id}`,
                                    description: "New criterion",
                                    max_points: "1",
                                    increment: "0.5",
                                  });
                                })
                              }
                            >
                              Add criterion to {q.id}
                            </button>
                            <button
                              className="text-button"
                              disabled={locked || busy}
                              onClick={() =>
                                replaceQuestions(
                                  rubric!.questions.filter((_, i) => i !== qi),
                                )
                              }
                            >
                              Remove question {q.id}
                            </button>
                          </td>
                          <td>{q.max_points}</td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot>
                      <tr>
                        <th>Total</th>
                        <th>
                          {rubric.max_points} / {detail.max_points}
                        </th>
                      </tr>
                    </tfoot>
                  </table>
                  <button
                    className="secondary"
                    disabled={locked || busy}
                    onClick={() => {
                      let id = 1;
                      while (rubric!.questions.some((q) => q.id === `Q${id}`))
                        id++;
                      replaceQuestions([
                        ...rubric!.questions,
                        {
                          id: `Q${id}`,
                          type: "text",
                          prompt: "",
                          reference_answer: "",
                          max_points: "1",
                          criteria: [
                            {
                              id: "c1",
                              description: "New criterion",
                              max_points: "1",
                              increment: "0.5",
                            },
                          ],
                        },
                      ]);
                    }}
                  >
                    Add question
                  </button>
                </>
              ) : (
                <p className="muted">
                  Enter a valid rubric JSON document below.
                </p>
              )}
            </div>
            {rubric?.source && (
              <div className="card helper">
                <RubricPDFImport
                  assignmentId={detail.id}
                  sourceId={rubric.source.document_id}
                  aiRequestId={rubric.source.ai_request_id}
                  assignmentBudget={detail.budget_limit_usd}
                  assignmentMax={detail.max_points}
                  busy={busy}
                  perform={perform}
                  onDraft={(draft) => {
                    setVersionId("new");
                    setText(JSON.stringify(draft, null, 2));
                  }}
                />
              </div>
            )}
          </div>
          <details className="rubric-advanced">
            <summary>Additional options</summary>
            <button
              className="secondary"
              disabled={busy || locked}
              onClick={() => setText(JSON.stringify(sample, null, 2))}
            >
              Load synthetic rubric
            </button>
            <label>
              Import rubric JSON
              <input
                type="file"
                accept=".json,application/json"
                disabled={busy || locked}
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file)
                    void perform(async () => {
                      setText(await file.text());
                      setEditingJson(true);
                    });
                }}
              />
            </label>
            <button
              className="text-button"
              onClick={() => setEditingJson(!editingJson)}
            >
              {editingJson ? "Hide" : "Show"} full rubric JSON
            </button>
            {editingJson && (
              <label>
                Rubric JSON
                <textarea
                  className="code"
                  rows={18}
                  value={text}
                  disabled={busy || locked}
                  onChange={(e) => setText(e.target.value)}
                />
              </label>
            )}
          </details>
          {rubric && (
            <RubricAIReview
              rubric={rubric}
              busy={busy}
              locked={locked}
              onChange={(next) => setText(JSON.stringify(next, null, 2))}
            />
          )}
          {rubric?.source && (
            <label>
              <input
                type="checkbox"
                checked={rubric.source.reviewed}
                disabled={locked || busy}
                onChange={(e) => {
                  const next = structuredClone(rubric!);
                  next.source!.reviewed = e.target.checked;
                  next.unresolved_flags = (next.unresolved_flags ?? []).filter(
                    (f) => f !== "SOURCE_REVIEW_REQUIRED",
                  );
                  if (!e.target.checked)
                    next.unresolved_flags.push("SOURCE_REVIEW_REQUIRED");
                  setText(JSON.stringify(next, null, 2));
                }}
              />
              I checked the original marking scheme and confirmed each
              question’s marks and scoring rules.
            </label>
          )}
          {!!rubric?.unresolved_flags?.length && (
            <p className="alert">
              Unresolved: {rubric.unresolved_flags.join(", ")}
            </p>
          )}
          <p className="rubric-confirm-note">
            Check each question’s marks and the total above. Save your draft,
            then confirm the distribution to continue.
          </p>
          <div className="actions">
            <button
              disabled={busy || locked || !rubric || !rubric.questions.length}
              onClick={() =>
                void perform(async () => {
                  const value = JSON.parse(text);
                  if (version)
                    await api.json(`/rubrics/${version.id}`, "PATCH", {
                      expected_revision: version!.revision,
                      rubric: value,
                    });
                  else
                    await api.json(
                      `/assignments/${detail.id}/rubrics`,
                      "POST",
                      value,
                    );
                  await refresh();
                })
              }
            >
              Save draft
            </button>
            {locked ? (
              <button
                className="secondary"
                disabled={busy}
                onClick={() =>
                  void perform(async () => {
                    await api.json(
                      `/assignments/${detail.id}/rubrics`,
                      "POST",
                      version.rubric,
                    );
                    await refresh();
                  })
                }
              >
                Create new draft
              </button>
            ) : (
              <button
                className="secondary"
                disabled={
                  busy ||
                  !version ||
                  dirty ||
                  !!rubric?.unresolved_flags?.length ||
                  (!!rubric?.source && !rubric.source.reviewed)
                }
                onClick={() =>
                  void perform(async () => {
                    await api.json(`/rubrics/${version!.id}/approve`, "POST", {
                      expected_revision: version!.revision,
                    });
                    await refresh();
                    onConfirmed?.();
                  })
                }
              >
                Confirm mark distribution
              </button>
            )}
            {dirty && (
              <span className="muted">Save changes before approval.</span>
            )}
          </div>
        </>
      )}
    </section>
  );
}
