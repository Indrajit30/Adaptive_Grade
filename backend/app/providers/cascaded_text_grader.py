"""Bounded text grading with the same cheap-first, criterion-level escalation policy."""

from decimal import Decimal

from backend.app.domain.rubric import Question
from backend.app.providers.openai_grader import OpenAIGrader
from backend.app.services.grading_policy import score_disagreement


class CascadedTextGrader(OpenAIGrader):
    def grade(self, question, answer, evidence):
        economy = self.settings.typed_economy_mode
        result = super().grade(question, answer, evidence)
        # Explicit legacy profiles retain their original single-model behavior.
        if not self.call_id or (
            not economy
            and not self.settings.visual_final_model
            and self.settings.grading_routing_policy == "legacy"
        ):
            return result
        # Routine machine proposals need final release approval, not an uncertainty
        # escalation. Keep actual reading, policy and grading flags intact.
        result.flags = [flag for flag in result.flags if flag != "AI_PROPOSAL_REVIEW"]
        models = list(
            dict.fromkeys(
                filter(
                    None,
                    [
                        self.settings.openai_model,
                        self.settings.visual_verification_model,
                        None if economy else self.settings.visual_final_model,
                    ],
                )
            )
        )[: self.settings.visual_max_attempts]
        steps = [
            {"tier": 1, "model": models[0], "criterion_ids": [c.id for c in question.criteria]}
        ]
        audit = {
            score.id
            for score in result.criteria
            if not economy
            and "partial credit" in (question.reference_answer or "").lower()
            and score.points is not None
            and score.points < next(c.max_points for c in question.criteria if c.id == score.id)
        }
        stop = {
            "BUDGET_LIMIT",
            "LIVE_API_DISABLED",
            "PRICING_UNAVAILABLE",
            "PROVIDER_TIMEOUT",
            "PROVIDER_CONNECTION",
            "PROVIDER_ERROR",
            "PROVIDER_USAGE_UNCERTAIN",
            "PROVIDER_REQUEST_PENDING",
            "PROVIDER_RATE_LIMIT",
        }
        for tier, model in enumerate(models[1:], start=2):
            pending = {score.id for score in result.criteria if score.points is None}
            if economy and set(result.flags) & {
                "POLICY_GAP",
                "SCORING_POLICY_GAP",
                "RUBRIC_POLICY_CONFLICT",
            }:
                break
            if not economy and result.flags and not pending:
                pending = {score.id for score in result.criteria}
            if (
                self.settings.grading_routing_policy in {"selective-v1", "selective-v2"}
                and tier == 3
            ):
                if set(result.flags) & {
                    "POLICY_GAP",
                    "SCORING_POLICY_GAP",
                    "RUBRIC_POLICY_CONFLICT",
                }:
                    break
                if not any(score.points is None for score in result.criteria):
                    break
            if tier == 2:
                pending |= audit
            if not pending or set(result.flags) & stop:
                break
            values = question.model_dump(mode="json")
            values["criteria"] = [c for c in values["criteria"] if c["id"] in pending]
            values["max_points"] = str(
                sum((Decimal(c["max_points"]) for c in values["criteria"]), Decimal(0))
            )
            target = Question.model_validate(values)
            grader = OpenAIGrader(
                engine=self.engine,
                tenant_id=self.tenant_id,
                run_id=self.run_id,
                run_cap=self.run_cap,
                sources=self.sources,
                settings=self.settings.model_copy(update={"openai_model": model}),
            )
            checked = grader.grade(target, answer, evidence)
            checked.flags = [flag for flag in checked.flags if flag != "AI_PROPOSAL_REVIEW"]
            steps.append({"tier": tier, "model": model, "criterion_ids": sorted(pending)})
            if grader.call_id:
                self.call_id, self.model = grader.call_id, grader.model
            if set(checked.flags) & stop:
                result.flags = list(dict.fromkeys([*result.flags, *checked.flags]))
                break
            replacements = {score.id: score for score in checked.criteria}
            result.flags = list(checked.flags)
            for index, first in enumerate(result.criteria):
                second = replacements.get(first.id)
                if second is None:
                    continue
                if (
                    not economy
                    and tier < 3
                    and first.points is not None
                    and second.points is not None
                    and score_disagreement(
                        first.points, second.points, self.settings.grading_routing_policy
                    )
                ):
                    first.points = None
                    first.reason = (
                        "AI checks disagree about partial credit; further review is required."
                    )
                    result.flags.append("MODEL_DISAGREEMENT")
                else:
                    result.criteria[index] = second
        result.visual_provenance = {
            "cascade_steps": steps,
            "cascade_policy": self.settings.grading_routing_policy
            if self.settings.grading_routing_policy != "legacy"
            else "luna-terra-sol-v1",
        }
        return result
