import { expect, it } from "vitest";
import type { Score } from "./api";
import { recheckConcern } from "./recheckConcerns";

it("distinguishes processing failures from ambiguous handwriting", () => {
  const concern = recheckConcern({
    points: null,
    reason: "BUDGET_LIMIT",
    evaluation_status: "unprocessed",
  } as Score);
  expect(concern.title).toBe("Not graded");
  expect(concern.message).toContain(
    "not a judgment that the answer is wrong or ambiguous",
  );
  expect(concern.details).toEqual([]);
});

it("does not invent a specific ambiguity for older results lacking an explanation", () => {
  const concern = recheckConcern({
    points: null,
    assessment: { recognition: "uncertain", flags: [] },
  } as unknown as Score);
  expect(concern.title).toBe("Unclear reading");
  expect(concern.details).toEqual([
    "The AI did not save a more specific explanation of which writing was unclear.",
  ]);
});

it("shows actual conflicting readings without replacing them with the expected answer", () => {
  const concern = recheckConcern({
    points: null,
    assessment: {
      flags: ["MODEL_DISAGREEMENT"],
      alternative_readings: ["-2.18", "2.18"],
      expected_answer: "2.18",
    },
  } as unknown as Score);
  expect(concern.title).toBe("AI checks disagree");
  expect(concern.details).toEqual(["-2.18", "2.18"]);
});
