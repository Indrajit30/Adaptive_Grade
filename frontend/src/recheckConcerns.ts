import type { QuestionGrade, Score } from "./api";

export function flaggedParts(question: QuestionGrade) {
  return question.criteria.filter(
    (score) => score.points === null || score.assessment?.requires_review,
  );
}

export function partLabel(question: QuestionGrade, score: Score) {
  const saved = score.assessment?.subquestion_id;
  if (saved && saved !== question.question_id) return saved;
  const letter = score.description?.match(/^\s*\(([a-z])\)/i)?.[1];
  return letter
    ? `${question.question_id}.${letter.toLowerCase()}`
    : `${question.question_id} · ${score.description ?? score.id}`;
}

export function recheckConcern(score: Score) {
  const assessment = score.assessment;
  const flags = assessment?.flags ?? [];
  const details = [
    ...new Set(
      (assessment?.alternative_readings ?? [])
        .map((s) => s.trim())
        .filter(Boolean),
    ),
  ];
  if (score.evaluation_status === "unprocessed") {
    return {
      title: "Not graded",
      message:
        "Processing stopped before this part was assessed. This is not a judgment that the answer is wrong or ambiguous.",
      details: [],
    };
  }
  if (flags.includes("IMAGE_OCR_CONTRADICTION")) {
    return {
      title: "Conflicting readings",
      message: "The image reading and saved transcription disagree.",
      details: details.length
        ? details
        : [
            "The AI did not save the conflicting text, so the exact difference is unavailable. Compare its reading with the original answer.",
          ],
    };
  }
  if (flags.includes("MODEL_DISAGREEMENT")) {
    return {
      title: "AI checks disagree",
      message:
        "Separate AI checks produced different readings or marks for this part.",
      details: details.length
        ? details
        : [
            "The saved result does not identify the exact difference. Check the original answer and proposed marks.",
          ],
    };
  }
  if (
    flags.includes("MULTIPLE_PLAUSIBLE_READINGS") ||
    details.length ||
    assessment?.recognition === "uncertain"
  ) {
    return {
      title: "Unclear reading",
      message:
        "The writing has more than one possible reading, or part of it could not be read confidently.",
      details: details.length
        ? details
        : [
            "The AI did not save a more specific explanation of which writing was unclear.",
          ],
    };
  }
  if (assessment?.structure === "uncertain") {
    return {
      title: "Answer location unclear",
      message:
        "The AI could not confidently match this answer area to the question part.",
      details,
    };
  }
  if (assessment?.grading === "policy_gap") {
    return {
      title: "Marking rule unclear",
      message:
        "The supplied marking scheme does not clearly cover how to score this answer.",
      details,
    };
  }
  return {
    title: score.points === null ? "Marks incomplete" : "Marks need checking",
    message:
      score.points === null
        ? "Marks are still missing for this part."
        : "Check how the proposed marks apply the marking scheme.",
    details,
  };
}
