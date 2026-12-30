import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Question } from "./api";

export interface CodeTests {
  question_id: string;
  criterion_id: string;
  cases: { stdin: string; expected_stdout: string }[];
}

export default function CodingInput({
  assignmentId,
  rubricId,
  questions,
  answers,
  onAnswer,
  tests,
  onTests,
  onFilename,
  disabled,
}: {
  assignmentId: string;
  rubricId: string;
  questions: Question[];
  answers: Record<string, string>;
  onAnswer: (questionId: string, code: string) => void;
  tests: CodeTests[];
  onTests: (tests: CodeTests[]) => void;
  onFilename: (filename: string) => void;
  disabled: boolean;
}) {
  const testsTouched = useRef(false);
  const updateTests = (next: CodeTests[]) => {
    testsTouched.current = true;
    onTests(next);
  };
  useEffect(() => {
    let alive = true;
    if (rubricId && tests.length === 0) {
      void api
        .json<{ tests: CodeTests[] }>(
          `/assignments/${assignmentId}/coding-tests?rubric_version_id=${rubricId}`,
        )
        .then((saved) => {
          if (alive && !testsTouched.current) onTests(saved.tests);
        })
        .catch(() => {});
    }
    return () => {
      alive = false;
    };
  }, [assignmentId, rubricId]);
  const [runner, setRunner] = useState<boolean | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    void api
      .json<{ runner_available: boolean }>("/coding/status")
      .then((status) => {
        if (alive) setRunner(status.runner_available);
      })
      .catch(() => {
        if (alive) setRunner(false);
      });
    return () => {
      alive = false;
    };
  }, []);
  const updateCase = (
    group: number,
    index: number,
    name: "stdin" | "expected_stdout",
    value: string,
  ) =>
    updateTests(
      tests.map((t, i) =>
        i === group
          ? {
              ...t,
              cases: t.cases.map((c, j) =>
                j === index ? { ...c, [name]: value } : c,
              ),
            }
          : t,
      ),
    );
  return (
    <div className="coding-intake">
      <p className="fine-print">
        Python · Upload a .py file or paste the source for each question. Code
        review uses Luna, with Terra only for unresolved work.
      </p>
      {questions.map((question) => (
        <section className="coding-question" key={question.id}>
          <h3>
            {question.id} · {Number(question.max_points)} marks
          </h3>
          {question.prompt && <p>{question.prompt}</p>}
          <label>
            Python file for {question.id}
            <input
              type="file"
              accept=".py,text/x-python,text/plain"
              disabled={disabled}
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (!file) return;
                if (
                  !file.name.toLowerCase().endsWith(".py") ||
                  file.size > 80000
                ) {
                  setError(
                    "Choose a .py file containing at most 20,000 characters.",
                  );
                  return;
                }
                void file
                  .arrayBuffer()
                  .then((bytes) => {
                    const code = new TextDecoder("utf-8", {
                      fatal: true,
                    }).decode(bytes);
                    if (code.length > 20000 || code.includes("\0"))
                      throw new Error(
                        "Source must be UTF-8 Python, at most 20,000 characters.",
                      );
                    onAnswer(question.id, code);
                    onFilename(file.name);
                    setError("");
                  })
                  .catch(() =>
                    setError(
                      "Could not read this file. Upload UTF-8 Python source or paste it below.",
                    ),
                  );
              }}
            />
          </label>
          <label>
            Python code for {question.id}
            <textarea
              className="code-input"
              spellCheck={false}
              rows={9}
              maxLength={20000}
              value={answers[question.id] ?? ""}
              disabled={disabled}
              placeholder="Paste Python source here"
              onChange={(event) => onAnswer(question.id, event.target.value)}
            />
          </label>
        </section>
      ))}
      {!questions.length && (
        <p role="alert">
          Save a rubric with question criteria before adding code.
        </p>
      )}
      {error && (
        <p className="alert" role="alert">
          {error}
        </p>
      )}
      <details className="coding-tests">
        <summary>
          Input/output tests (optional)
          {tests.length > 0 && ` · ${tests.length} saved groups`}
        </summary>
        <p>
          Map tests to a rubric criterion. All tests in that group must pass to
          earn that criterion’s marks; otherwise it earns zero. Surrounding
          output whitespace is ignored. Other criteria use code review.
        </p>
        <p
          className={runner === false ? "alert warning" : "fine-print"}
          role="status"
        >
          {runner === null
            ? "Checking isolated runner…"
            : runner
              ? "Isolated Python runner ready."
              : "The isolated runner is unavailable. Code review still works; test-backed marks will stay ungraded until the runner is available."}
        </p>
        <p className="fine-print">
          Programs read standard input and print their result. Python standard
          library only. Each test has a 2-second CPU limit, 8-second wall limit,
          128 MB memory and 16 KB output limit. There is no network or access to
          your computer’s files.
        </p>
        {tests.map((test, group) => {
          const question = questions.find((q) => q.id === test.question_id);
          return (
            <div className="coding-test-group" key={group}>
              <label>
                Criterion for test group {group + 1}
                <select
                  disabled={disabled}
                  value={`${test.question_id}:${test.criterion_id}`}
                  onChange={(event) => {
                    const [qid, cid] = event.target.value.split(":");
                    updateTests(
                      tests.map((t, i) =>
                        i === group
                          ? { ...t, question_id: qid, criterion_id: cid }
                          : t,
                      ),
                    );
                  }}
                >
                  {questions.flatMap((q) =>
                    q.criteria.map((c) => (
                      <option
                        key={`${q.id}:${c.id}`}
                        value={`${q.id}:${c.id}`}
                        disabled={tests.some(
                          (t, i) =>
                            i !== group &&
                            t.question_id === q.id &&
                            t.criterion_id === c.id,
                        )}
                      >
                        {q.id} · {c.description} ({Number(c.max_points)} marks)
                      </option>
                    )),
                  )}
                </select>
              </label>
              {test.cases.map((item, index) => (
                <div className="coding-test-case" key={index}>
                  <label>
                    Input {group + 1}.{index + 1}
                    <textarea
                      className="code-input"
                      rows={2}
                      maxLength={8000}
                      disabled={disabled}
                      value={item.stdin}
                      onChange={(event) =>
                        updateCase(group, index, "stdin", event.target.value)
                      }
                    />
                  </label>
                  <label>
                    Expected output {group + 1}.{index + 1}
                    <textarea
                      className="code-input"
                      rows={2}
                      maxLength={16000}
                      disabled={disabled}
                      value={item.expected_stdout}
                      onChange={(event) =>
                        updateCase(
                          group,
                          index,
                          "expected_stdout",
                          event.target.value,
                        )
                      }
                    />
                  </label>
                  {test.cases.length > 1 && (
                    <button
                      type="button"
                      className="secondary"
                      disabled={disabled}
                      onClick={() =>
                        updateTests(
                          tests.map((t, i) =>
                            i === group
                              ? {
                                  ...t,
                                  cases: t.cases.filter((_, j) => j !== index),
                                }
                              : t,
                          ),
                        )
                      }
                    >
                      Remove test
                    </button>
                  )}
                </div>
              ))}
              <div className="button-row">
                <button
                  type="button"
                  className="secondary"
                  disabled={
                    disabled ||
                    test.cases.length >= 10 ||
                    tests.reduce((n, t) => n + t.cases.length, 0) >= 20
                  }
                  onClick={() =>
                    updateTests(
                      tests.map((t, i) =>
                        i === group
                          ? {
                              ...t,
                              cases: [
                                ...t.cases,
                                { stdin: "", expected_stdout: "" },
                              ],
                            }
                          : t,
                      ),
                    )
                  }
                >
                  Add test
                </button>
                <button
                  type="button"
                  className="secondary"
                  disabled={disabled}
                  onClick={() =>
                    updateTests(tests.filter((_, i) => i !== group))
                  }
                >
                  Remove group
                </button>
              </div>
              {!question && (
                <p role="alert">Choose a criterion from the current rubric.</p>
              )}
            </div>
          );
        })}
        <button
          type="button"
          className="secondary"
          disabled={
            disabled ||
            tests.length >= questions.reduce((n, q) => n + q.criteria.length, 0)
          }
          onClick={() => {
            const next = questions
              .flatMap((q) => q.criteria.map((c) => ({ q, c })))
              .find(
                ({ q, c }) =>
                  !tests.some(
                    (t) => t.question_id === q.id && t.criterion_id === c.id,
                  ),
              );
            if (next)
              updateTests([
                ...tests,
                {
                  question_id: next.q.id,
                  criterion_id: next.c.id,
                  cases: [{ stdin: "", expected_stdout: "" }],
                },
              ]);
          }}
        >
          Add test group
        </button>
      </details>
    </div>
  );
}
