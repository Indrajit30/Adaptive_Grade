"""Visual routing and bounded, criterion-specific fallbacks with original evidence."""

import json
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from backend.app.domain.grading import CriterionAssessment, CriterionScore, GradeResult
from backend.app.domain.requests import TypedAnswer
from backend.app.domain.rubric import Question
from backend.app.graders.deterministic import DeterministicGrader
from backend.app.models import Question as QuestionRow
from backend.app.providers import visual_grader
from backend.app.services import visual_sources
from backend.app.services import workflow as flow


def failed(question, strategy, code):
    return GradeResult(
        question_id=question.id,
        answer_status="ambiguous",
        grading_strategy=strategy,
        criteria=[
            CriterionScore(
                id=c.id,
                points=None,
                reason=code,
                assessment=CriterionAssessment(
                    subquestion_id=visual_grader.subquestion(question, c), flags=[code]
                ),
            )
            for c in question.criteria
        ],
    )


def subset(question, ids):
    values = question.model_dump(mode="json")
    values["criteria"] = [c for c in values["criteria"] if c["id"] in ids]
    values["max_points"] = str(
        sum((Decimal(c["max_points"]) for c in values["criteria"]), Decimal(0))
    )
    return Question.model_validate(values)


def observations(session, actor, submission_id, context):
    previous = {
        key: {"text": value.text, "status": str(value.status)} for key, value in context.items()
    }
    paper = flow.submission_access(session, actor, submission_id)
    for qid, decision in flow.latest_decisions(session, paper).items():
        question_row = session.get(QuestionRow, qid)
        previous.setdefault(question_row.external_id, {})["criterion_observations"] = [
            {"criterion_id": c["id"], "observation": c.get("assessment")}
            for c in decision.criterion_scores
            if c.get("assessment")
        ]
    for correction in visual_sources.corrected(session, actor, submission_id):
        if correction.correction["kind"] == "recognition":
            previous.setdefault(correction.question_id, {})["human_corrected_observation"] = (
                correction.correction
            )
    return previous


def verify_observations(question, result, context):
    if not any(c.math_check for c in question.criteria):
        return
    scores = {c.id: c for c in result.criteria}
    visible = []
    fields = {}
    for criterion in question.criteria:
        score = scores.get(criterion.id)
        if not score or not score.assessment or score.assessment.recognition != "resolved":
            continue
        visible.extend(score.assessment.observed_working)
        value = score.assessment.observed_answer
        if value:
            label = criterion.math_check.answer_label if criterion.math_check else None
            visible.append(f"{label} = {value}" if label else value)
            if criterion.math_check and criterion.math_check.mode == "value" and score.evidence:
                fields[label] = (value, score.evidence)
    if not visible:
        return
    checked_context = {
        **context,
        question.id: flow.AnswerContext(
            text="\n".join(visible),
            status="answered",
            evidence=[e for s in result.criteria for e in s.evidence],
            flags=[],
            resolved_fields=fields,
        ),
    }
    verified = flow.verify_math(
        question,
        TypedAnswer(question_id=question.id, status="answered", text="\n".join(visible)),
        checked_context,
    )
    result.math_verification = verified.math_verification
    local = {c.id: c for c in verified.criteria}
    for report in verified.math_verification:
        score = scores.get(report.criterion_id)
        if (
            score
            and score.points is not None
            and local[score.id].points is not None
            and report.outcome == "fail"
            and score.points > 0
        ):
            score.points = None
            score.assessment.grading = "uncertain"
            score.assessment.requires_review = True
            score.assessment.flags.append("MATH_VALIDATION_CONFLICT")


def safe_sources(*args, **kwargs):
    try:
        return visual_sources.sources(*args, **kwargs)
    except flow.WorkflowError as exc:
        if exc.status != 422:
            raise
        return [], ["VISUAL_RENDER_FAILED"]


def grade(session, actor, run, submission, segment, question, file, context):
    context = corrected_contexts(session, actor, submission, context)
    settings = flow.get_settings().model_copy(
        update={
            "grading_style": (run.options or {}).get("grading_style", "normal"),
            "grading_routing_policy": (run.options or {}).get("routing_policy", "legacy"),
        }
    )
    economy = (run.options or {}).get("model_profile") == "typed-economy"
    if economy:
        settings = settings.model_copy(
            update={"visual_final_model": None, "typed_economy_mode": True}
        )
    strategy = run.grading_strategy
    options = run.options or {}
    primary_model = options.get("grading_model") or settings.visual_grading_model
    target = set(
        (options.get("criterion_ids") or {}).get(question.id) or [c.id for c in question.criteria]
    )
    selected = subset(question, target)
    corrections = [
        c
        for c in visual_sources.corrected(session, actor, submission.id)
        if c.question_id == question.id
        or c.correction.get("assigned_from", {}).get("question_id") == question.id
    ]
    corrections = [
        SimpleNamespace(
            id=c.id,
            correction=c.correction,
            criterion_ids=c.criterion_ids
            if c.question_id == question.id
            else c.correction["assigned_from"]["criterion_ids"],
        )
        for c in corrections
    ]
    latest_correction = {cid: c.id for c in corrections for cid in c.criterion_ids}
    corrections = [
        SimpleNamespace(
            id=c.id,
            correction=c.correction,
            criterion_ids=[cid for cid in c.criterion_ids if latest_correction[cid] == c.id],
        )
        for c in corrections
        if any(latest_correction[cid] == c.id for cid in c.criterion_ids)
    ]
    # A human "unreadable" decision remains unresolved and is never filled from the key.
    unreadable = {
        cid
        for c in corrections
        if c.correction.get("observed_status") == "illegible"
        for cid in c.criterion_ids
    }
    needs = target - unreadable
    if not needs:
        result = failed(question, strategy, "HUMAN_MARKED_UNREADABLE")
        return (
            merge_prior(session, actor, submission, question, result, target),
            "local-review",
            "human-source",
            0,
            visual_grader.VERSION,
            None,
        )
    selected = subset(question, needs)
    recognized = {
        cid: c
        for c in corrections
        if c.correction["kind"] == "recognition"
        and c.correction["observed_status"] in {"answered", "blank"}
        for cid in c.criterion_ids
    }
    if (
        not unreadable
        and question.type in {"numeric", "mcq"}
        and needs <= set(recognized)
        and len({recognized[cid].correction["text"] for cid in needs}) == 1
    ):
        human = recognized[next(iter(needs))]
        value = human.correction["text"]
        original = context[question.id].evidence[0]
        citation = original.model_copy(update={"excerpt": value, "quote_verified": True})
        local = DeterministicGrader().grade(
            question,
            TypedAnswer(
                question_id=question.id, status=human.correction["observed_status"], text=value
            ),
            citation,
        )
        local.grading_strategy = strategy
        local.visual_provenance = {
            "effective_strategy": "deterministic",
            "source_correction_ids": [str(c.id) for c in corrections],
        }
        for score in local.criteria:
            score.assessment = CriterionAssessment(
                subquestion_id=visual_grader.subquestion(
                    question, next(c for c in question.criteria if c.id == score.id)
                ),
                observed_status=human.correction["observed_status"],
                observed_answer=value,
                recognition="resolved",
                structure="resolved",
                grading="resolved" if score.points is not None else "uncertain",
                expected_answer=json.dumps(question.expected.model_dump(mode="json"))
                if question.expected
                else None,
                requires_review=score.points is None,
            )
        return (
            merge_prior(session, actor, submission, question, local, target),
            "deterministic",
            "local-rules-v1",
            0,
            visual_grader.VERSION,
            None,
        )
    calls = []

    def track(identifier, cached):
        calls.append((identifier, cached))

    supporting = []
    if segment.text.strip():
        supporting.append(
            {
                "text": segment.text[:12000],
                "status": segment.answer_status,
                "authoritative": False,
                "source_flags": segment.source.get("flags", []),
            }
        )
    for correction in corrections:
        if correction.correction["kind"] == "recognition":
            supporting.append(
                {
                    "human_corrected": True,
                    "criteria": correction.criterion_ids,
                    **correction.correction,
                }
            )
    previous = observations(session, actor, submission.id, context)
    for qid, ctx in context.items():
        previous.setdefault(qid, {})["resolved_student_values"] = {
            str(label): value for label, (value, _) in ctx.resolved_fields.items()
        }
    previous = {key: value for key, value in previous.items() if key in question.depends_on}
    raw, flags = safe_sources(
        session,
        actor,
        submission,
        segment,
        question_id=question.id,
        context="page" if options.get("image_scope") == "full_page" else "crop",
    )
    error = None
    if "VISUAL_CONTEXT_LIMIT" in flags:
        error = "VISUAL_CONTEXT_LIMIT"
        result = failed(selected, strategy, error)
    elif not raw:
        result = failed(selected, strategy, flags[0] if flags else "VISUAL_INPUT_UNAVAILABLE")
    else:
        data, error = visual_grader.generate(
            engine=session.get_bind().engine,
            actor=actor,
            run=run,
            settings=settings,
            question=selected,
            pictures=raw,
            file=file,
            strategy=strategy,
            supporting=supporting,
            previous=previous,
            corrections=[{"criterion_ids": c.criterion_ids, **c.correction} for c in corrections],
            model=primary_model,
            force=bool(options.get("force_reprocess")),
            on_call=track,
        )
        result = (
            GradeResult.model_validate(data)
            if data
            else failed(selected, strategy, error or "VISUAL_GRADING_FAILED")
        )
    for score in result.criteria:
        # Cached results carry observations, but evidence must reference the current source file.
        for evidence in score.evidence:
            if evidence.sha256 != file.sha256:
                raise flow.WorkflowError(409, "Cached visual evidence belongs to another original")
            evidence.file_id = str(file.id)
        if flags and score.assessment:
            score.points = None
            score.assessment.structure = "uncertain"
            score.assessment.requires_review = True
            score.assessment.flags.extend(flags)
    verify_observations(question, result, context)
    # Escalate only unresolved criteria. Each model is called at most once per question.
    verified_ids = set()
    policy = run.options or {}
    models = list(
        dict.fromkeys(
            filter(
                None,
                [
                    primary_model,
                    policy.get("verification_model", settings.visual_verification_model),
                    policy.get("final_model", settings.visual_final_model),
                ],
            )
        )
    )
    limit = min(settings.visual_max_attempts, options.get("max_visual_attempts", 3))
    models = models[: min(limit, 2) if economy else limit]
    # A deduction under a partial-credit rubric merits a targeted second check,
    # even when the first model reports no uncertainty. Full-credit parts stay local.
    partial_credit_audit = {
        score.id
        for score in result.criteria
        if not economy
        and len(models) >= 2
        and "partial credit" in (question.reference_answer or "").lower()
        and score.points is not None
        and score.assessment
        and score.assessment.observed_status == "answered"
        and score.points < next(c.max_points for c in question.criteria if c.id == score.id)
    }
    steps = [{"tier": 1, "model": primary_model, "criterion_ids": sorted(needs), "error": error}]
    stop_errors = {
        "BUDGET_LIMIT",
        "LIVE_API_DISABLED",
        "PRICING_UNAVAILABLE",
        "PROVIDER_INPUT_LIMIT",
        "PROVIDER_USAGE_UNCERTAIN",
        "PROVIDER_REQUEST_PENDING",
        "VISUAL_CONTEXT_LIMIT",
        "INPUT_TOKEN_COUNT_FAILED",
        "PROVIDER_TIMEOUT",
        "PROVIDER_CONNECTION",
        "PROVIDER_ERROR",
        "PROVIDER_RATE_LIMIT",
    }
    for tier, model in enumerate(models[1:], start=2):
        verify_observations(question, result, context)
        pending = [
            score.id
            for score in result.criteria
            if score.points is None
            or (not economy and score.assessment and score.assessment.requires_review)
        ]
        if tier == 3 and options.get("routing_policy") in {"selective-v1", "selective-v2"}:
            from backend.app.services.grading_policy import sol_needed

            pending = [
                score.id for score in result.criteria if score.id in pending and sol_needed(score)
            ]
        if tier == 2:
            pending = list(dict.fromkeys([*pending, *sorted(partial_credit_audit)]))
        if (
            not pending
            or not raw
            or error in stop_errors
            or len(calls) >= settings.visual_max_question_calls
        ):
            break
        narrowed = subset(question, set(pending))
        structural = any(
            s.assessment and s.assessment.structure != "resolved"
            for s in result.criteria
            if s.id in pending
        )
        pictures, more_flags = safe_sources(
            session,
            actor,
            submission,
            segment,
            question_id=question.id,
            context="page" if structural else "expanded",
        )
        # Sol receives concrete automated concerns, never a fabricated human correction.
        findings = (
            [
                {
                    "criterion_id": score.id,
                    "reason": score.reason[:500],
                    "assessment": {
                        "flags": score.assessment.flags[:16],
                        "recognition": score.assessment.recognition,
                        "structure": score.assessment.structure,
                        "grading": score.assessment.grading,
                        "observed_answer": (score.assessment.observed_answer or "")[:1000],
                        "alternative_readings": [
                            reading[:200] for reading in score.assessment.alternative_readings[:3]
                        ],
                    }
                    if score.assessment
                    else None,
                }
                for score in result.criteria
                if score.id in pending
            ]
            if tier == 3
            else None
        )
        data, error = (
            visual_grader.generate(
                engine=session.get_bind().engine,
                actor=actor,
                run=run,
                settings=settings,
                question=narrowed,
                pictures=pictures,
                file=file,
                strategy=strategy,
                supporting=supporting,
                previous=previous,
                corrections=[
                    {"criterion_ids": c.criterion_ids, **c.correction} for c in corrections
                ],
                model=model,
                purpose="adjudication" if tier == 3 else "verification",
                review_context=findings,
                force=bool(options.get("force_reprocess")),
                on_call=track,
            )
            if pictures and not more_flags
            else (None, more_flags[0] if more_flags else "VISUAL_INPUT_UNAVAILABLE")
        )
        steps.append({"tier": tier, "model": model, "criterion_ids": pending, "error": error})
        if data:
            by_id = {score.id: score for score in GradeResult.model_validate(data).criteria}
            for index, first in enumerate(result.criteria):
                second = by_id.get(first.id)
                if second is None:
                    continue
                if second.points is None:
                    if (
                        first.points is None
                        or tier == 3
                        or first.id in partial_credit_audit
                        or options.get("routing_policy") == "selective-v2"
                    ):
                        result.criteria[index] = second
                    continue
                from backend.app.services.grading_policy import score_disagreement

                disagreement = score_disagreement(
                    first.points, second.points, options.get("routing_policy")
                )
                if (
                    options.get("routing_policy") not in {"selective-v1", "selective-v2"}
                    and question.type in {"numeric", "mcq"}
                    and first.assessment
                    and second.assessment
                ):
                    a, b = first.assessment.observed_answer, second.assessment.observed_answer
                    disagreement |= bool(
                        a
                        and b
                        and first.assessment.recognition == "resolved"
                        and "".join(a.lower().split()) != "".join(b.lower().split())
                    )
                if disagreement and tier < 3 and not economy:
                    first.points = None
                    first.assessment.grading = "uncertain"
                    first.assessment.requires_review = True
                    first.assessment.flags.append("MODEL_DISAGREEMENT")
                    if second.assessment and second.assessment.observed_answer:
                        first.assessment.alternative_readings.append(
                            second.assessment.observed_answer
                        )
                else:
                    if second.assessment and all(
                        flag == "IMAGE_OCR_CONTRADICTION" for flag in second.assessment.flags
                    ):
                        second.assessment.requires_review = False
                    result.criteria[index] = second
                    if not second.assessment or not second.assessment.requires_review:
                        verified_ids.add(second.id)
        elif error:
            result.visual_provenance = {
                **(result.visual_provenance or {}),
                "targeted_verification_error": error,
            }
    result.visual_provenance = {
        **(result.visual_provenance or {}),
        "cascade_steps": steps,
        "cascade_policy": options.get("routing_policy")
        or ("luna-terra-sol-v1" if len(models) == 3 else "bounded-visual-cascade"),
    }
    # Exact choice/numeric checks operate on observed student text, never replace a reading.
    if question.type in {"mcq", "numeric"} and len(result.criteria) == len(question.criteria):
        good = [
            s
            for s in result.criteria
            if s.assessment
            and s.evidence
            and not any(f.startswith("INVALID_") for f in s.assessment.flags)
            and (
                s.assessment.observed_status == "blank"
                and not s.assessment.observed_answer
                or s.assessment.observed_status == "answered"
                and bool(s.assessment.observed_answer)
            )
            and s.assessment.recognition == "resolved"
            and s.assessment.structure == "resolved"
            and s.assessment.observed_status in {"answered", "blank"}
        ]
        if (
            len(good) == len(result.criteria)
            and len({s.assessment.observed_answer for s in good}) == 1
        ):
            observed = good[0].assessment.observed_answer or ""
            local = DeterministicGrader().grade(
                question,
                TypedAnswer(
                    question_id=question.id,
                    status=good[0].assessment.observed_status,
                    text=observed,
                ),
                good[0].evidence[0],
            )
            values = {s.id: s for s in local.criteria}
            for score in result.criteria:
                if (
                    values[score.id].points is not None
                    and "MODEL_DISAGREEMENT" not in score.assessment.flags
                ):
                    score.points = values[score.id].points
                    score.reason = (
                        "Deterministic comparison of the visually observed answer: "
                        + values[score.id].reason
                    )
                    score.assessment.grading = "resolved"
                    score.assessment.requires_review = (
                        bool(score.assessment.flags) and score.id not in verified_ids
                    )
    verify_observations(question, result, context)
    for correction in corrections:
        for cid in correction.criterion_ids:
            score = next((s for s in result.criteria if s.id == cid), None)
            if score is None:
                continue
            if correction.correction.get("observed_status") == "illegible":
                score.points = None
                score.assessment.observed_status = "illegible"
                score.assessment.recognition = "uncertain"
                score.assessment.requires_review = True
            elif correction.correction["kind"] == "recognition" and question.type in {
                "numeric",
                "mcq",
            }:
                human = "".join(correction.correction["text"].lower().split())
                seen = "".join((score.assessment.observed_answer or "").lower().split())
                if seen != human:
                    score.points = None
                    score.assessment.recognition = "uncertain"
                    score.assessment.requires_review = True
                    score.assessment.flags.append("HUMAN_OBSERVATION_CONFLICT")
    for cid in unreadable:
        if not any(s.id == cid for s in result.criteria):
            result.criteria.append(
                CriterionScore(
                    id=cid,
                    points=None,
                    reason="Human marked this answer unreadable",
                    assessment=CriterionAssessment(
                        observed_status="illegible", recognition="uncertain"
                    ),
                )
            )
    result.visual_provenance = {
        **(result.visual_provenance or {}),
        "source_flags": segment.source.get("flags", []),
        "provider_calls": [{"id": str(i), "cached": cached} for i, cached in calls],
        "render_version": visual_sources.VERSION,
        "confidence_calibrated": False,
    }
    merged = merge_prior(session, actor, submission, question, result, target)
    called = next((i for i, cached in reversed(calls) if not cached), None)
    return (
        merged,
        "openai-visual" if calls else "local-review",
        primary_model,
        max(step["tier"] for step in steps) if calls else 0,
        visual_grader.VERSION,
        called,
    )


def merge_prior(session, actor, submission, question, result, target):
    row = session.scalar(
        select(QuestionRow).where(
            QuestionRow.tenant_id == actor.tenant_id,
            QuestionRow.rubric_version_id == submission.rubric_version_id,
            QuestionRow.external_id == question.id,
        )
    )
    old = flow.latest_decisions(session, submission).get(row.id)
    prior = {c["id"]: CriterionScore.model_validate(c) for c in old.criterion_scores} if old else {}
    changed = {c.id: c for c in result.criteria}
    result.criteria = [
        changed[c.id]
        if c.id in changed
        else prior[c.id]
        if c.id in prior
        else CriterionScore(
            id=c.id,
            points=None,
            reason="Criterion has not been evaluated",
            assessment=CriterionAssessment(subquestion_id=visual_grader.subquestion(question, c)),
        )
        for c in question.criteria
    ]
    # Preserve human-resolved criteria outside the retry scope.
    for c in question.criteria:
        if c.id not in target and c.id in prior:
            result.criteria[[x.id for x in result.criteria].index(c.id)] = prior[c.id]
    result.validate_against(
        question, {str(e.file_id): e.sha256 for s in result.criteria for e in s.evidence}
    )
    return result


def context_from_result(question, result, old):
    fields = dict(old.resolved_fields)
    blocked = set(old.blocked_fields)
    rules = {c.id: c for c in question.criteria}
    labels = [
        c.math_check.answer_label
        for c in question.criteria
        if c.math_check and c.math_check.mode == "value"
    ]
    for score in result.criteria:
        rule = rules[score.id]
        if not rule.math_check or rule.math_check.mode != "value":
            continue
        label = rule.math_check.answer_label
        if labels.count(label) != 1:
            continue
        seen = score.assessment
        if (
            seen
            and seen.recognition == "resolved"
            and seen.structure == "resolved"
            and seen.observed_status == "answered"
            and seen.observed_answer
            and score.evidence
        ):
            fields[label] = (seen.observed_answer, score.evidence)
            blocked.discard(label)
        else:
            fields.pop(label, None)
            blocked.add(label)
    clear = [
        s
        for s in result.criteria
        if s.assessment
        and s.assessment.recognition == "resolved"
        and s.assessment.structure == "resolved"
    ]
    return flow.AnswerContext(
        text="\n".join(s.assessment.observed_answer or "" for s in clear),
        status="answered" if len(clear) == len(result.criteria) else "ambiguous",
        evidence=[e for s in clear for e in s.evidence] or old.evidence,
        flags=[],
        resolved_fields=fields,
        blocked_fields=blocked,
    )


def corrected_contexts(session, actor, submission, contexts):

    updated = {
        qid: flow.AnswerContext(
            text=c.text,
            status=c.status,
            evidence=list(c.evidence),
            flags=list(c.flags),
            resolved_fields=dict(c.resolved_fields),
            blocked_fields=set(c.blocked_fields),
        )
        for qid, c in contexts.items()
    }
    rubric = flow.rubric_access(session, actor, submission.rubric_version_id)
    questions = {q["id"]: q for q in rubric.content["questions"]}
    # Prior visual observations supply only approved labeled fields, never expected answers.
    for qid, decision in flow.latest_decisions(session, submission).items():
        row = session.get(QuestionRow, qid)
        contract = Question.model_validate(row.rules)
        scores = [CriterionScore.model_validate(s) for s in decision.criterion_scores]
        if any(s.assessment for s in scores) and not updated[row.external_id].resolved_fields:
            result = GradeResult(
                question_id=row.external_id, answer_status="answered", criteria=scores
            )
            updated[row.external_id] = context_from_result(
                contract, result, updated[row.external_id]
            )
    for correction in visual_sources.corrected(session, actor, submission.id):
        if correction.correction["kind"] != "recognition":
            continue
        q = questions[correction.question_id]
        for c in q["criteria"]:
            check = c.get("math_check")
            if (
                c["id"] not in correction.criterion_ids
                or not check
                or check.get("mode", "value") != "value"
            ):
                continue
            label = check.get("answer_label")
            value = correction.correction.get("text", "")
            target = updated[correction.question_id]
            if correction.correction["observed_status"] != "answered":
                target.resolved_fields.pop(label, None)
                target.blocked_fields.add(label)
            else:
                original = (
                    target.evidence[0]
                    if target.evidence
                    else contexts[correction.question_id].evidence[0]
                )
                citation = original.model_copy(update={"excerpt": value, "quote_verified": True})
                target.resolved_fields[label] = (value, [citation])
                target.blocked_fields.discard(label)
    return updated
