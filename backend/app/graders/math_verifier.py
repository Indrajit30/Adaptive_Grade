"""Rubric-authorized local checks and conservative cross-checks of model proposals."""

import re
from dataclasses import dataclass, field
from decimal import Decimal

from backend.app.domain.grading import (
    CriterionScore,
    Evidence,
    GradeResult,
    MathVerification,
    VerificationInput,
)
from backend.app.domain.math_expression import MathExpressionError, bounded, parse
from backend.app.domain.rubric import AnswerStatus

NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
LITERAL = re.compile(rf"^({NUMBER})\s*([A-Za-z%°µμ][A-Za-z%°µμ/²³^0-9_. -]*)?$")
SAFE_REVIEW_FLAGS = {"TRANSCRIPTION_GRADE_REVIEW_REQUIRED"}
VERSION = "decimal-math-v1"


@dataclass
class AnswerContext:
    text: str
    status: AnswerStatus
    evidence: list[Evidence]
    flags: list[str]
    resolved_fields: dict = field(default_factory=dict)
    blocked_fields: set = field(default_factory=set)


def observed_field(context, label):
    if label in context.blocked_fields:
        raise ReviewNeeded("This observed field is unresolved")
    if label in context.resolved_fields:
        value, citations = context.resolved_fields[label]
        if not citations or not any(value in (e.excerpt or "") for e in citations):
            raise ReviewNeeded("Observed value needs an exact source citation")
        return value, value, citations
    quote, value = select_field(context.text, label)
    return quote, value, evidence_for(quote, context.evidence)


class ReviewNeeded(ValueError):
    pass


def select_field(text, label):
    fields = [line.strip() for line in re.split(r"[\n;]", text) if line.strip()]
    if label:
        pattern = re.compile(rf"^{re.escape(label)}\s*[:=]\s*(.*)$")
        matches = [(field, pattern.fullmatch(field)) for field in fields]
        matches = [(field, match[1]) for field, match in matches if match]
    else:
        matches = [(field, field) for field in fields]
    if len(matches) != 1 or len(matches[0][0]) > 2000:
        raise ReviewNeeded("A unique, bounded answer field is required")
    quote, value = matches[0]
    if not value.strip():
        raise ReviewNeeded("The selected answer field is empty")
    return quote, value.strip()


def evidence_for(quote, sources):
    matches = []
    for source in sources:
        excerpt = source.excerpt or ""
        offset = excerpt.find(quote)
        if offset >= 0:
            if excerpt.find(quote, offset + 1) >= 0:
                raise ReviewNeeded("The selected field has ambiguous source occurrences")
            matches.append((source, offset))
    if len(matches) != 1:
        raise ReviewNeeded("The selected field needs a unique exact source citation")
    source, offset = matches[0]
    patch = {"excerpt": quote}
    if source.text_start is not None:
        patch.update(
            text_start=source.text_start + offset, text_end=source.text_start + offset + len(quote)
        )
    return [source.model_copy(update=patch)]


def literal(value):
    match = LITERAL.fullmatch(value.strip().replace("−", "-"))
    if not match:
        raise ReviewNeeded("A single explicit numeric result is required")
    return bounded(match[1]), (match[2] or "").strip()


def close(actual, expected, check):
    # Decimal precision matches the evaluator, independent of caller/global context.
    from decimal import localcontext

    with localcontext() as ctx:
        ctx.prec = 320
        return abs(actual - expected) <= max(check.abs_tol, abs(expected) * check.rel_tol)


def carried_inputs(check, contexts):
    values = {item.name: item.value for item in check.inputs}
    proof = []
    for item in check.inputs:
        if item.question_id is None:
            proof.append(VerificationInput(name=item.name, value=str(item.value)))
            continue
        source = contexts.get(item.question_id)
        if (
            source is None
            or item.answer_label not in source.resolved_fields
            and (source.status != AnswerStatus.ANSWERED or set(source.flags) - SAFE_REVIEW_FLAGS)
        ):
            raise ReviewNeeded("The earlier answer/source is missing or unresolved")
        quote, value, citation = observed_field(source, item.answer_label)
        actual, units = literal(value.split("=")[-1])
        if units:
            raise ReviewNeeded("A carried value with units needs human interpretation")
        values[item.name] = actual
        proof.append(
            VerificationInput(
                name=item.name,
                value=str(actual),
                question_id=item.question_id,
                evidence=citation,
            )
        )
    return values, proof


def check_route(check, context, values):
    quote, value, citation = observed_field(context, check.answer_label)
    parts = [part.strip() for part in value.split("=")]
    if any(not part for part in parts) or len(parts) > 8:
        raise ReviewNeeded("Incomplete or overlong calculation chain")
    if check.mode == "value":
        actual, unit = literal(parts[-1])
        if unit and unit != (check.units or ""):
            raise ReviewNeeded("Unexpected units or an unapproved unit conversion require review")
        expected = (
            [check.expected_value]
            if check.expected_value is not None
            else [
                parse(e).calculate(values, exact=not (check.abs_tol or check.rel_tol))
                for e in check.expressions
            ]
        )
        match = next((number for number in expected if close(actual, number, check)), None)
        passed = match is not None and unit == (check.units or "")
        return (
            passed,
            actual,
            match if match is not None else expected[0],
            None,
            citation,
            (
                "Matches an approved value and units"
                if passed
                else "Outside approved tolerance or units"
            ),
        )
    approved = [parse(e) for e in check.expressions]
    student = parse(parts[0])
    if not student.variables().issubset(values):
        raise ReviewNeeded("Unapproved expression inputs")
    selected = next(
        (
            index
            for index, node in enumerate(approved)
            if node.canonical(values) == student.canonical(values)
        ),
        None,
    )
    if selected is None:
        raise ReviewNeeded(
            "Expression is outside the approved forms; review alternative method/substitution"
        )
    expression = check.expressions[selected]
    if check.mode == "method":
        return (
            True,
            None,
            None,
            expression,
            citation,
            "Matches an explicitly approved expression form",
        )
    expected = approved[selected].calculate(values, exact=not (check.abs_tol or check.rel_tol))
    if len(parts) < 2:
        raise ReviewNeeded("A calculation check needs an explicit claimed result")
    # Do not silently replace a student's declared symbolic inputs with reference constants.
    for name in student.variables():
        if not any(
            re.match(rf"^\s*{re.escape(name)}\s*[:=]", part)
            for part in re.split(r"[\n;]", context.text)
        ):
            continue
        _, declared = select_field(context.text, name)
        declared_value, declared_units = literal(declared.split("=")[-1])
        if declared_units or declared_value != values[name]:
            raise ReviewNeeded("Declared symbolic input conflicts with this verification route")
    actual, unit = literal(parts[-1])
    if unit and unit != (check.units or ""):
        raise ReviewNeeded("Unexpected units or an unapproved unit conversion require review")
    chain = [student.calculate(values, exact=not (check.abs_tol or check.rel_tol))]
    for intermediate in parts[1:-1]:
        node = parse(intermediate)
        if not node.variables().issubset(values):
            raise ReviewNeeded("Unapproved intermediate inputs")
        chain.append(node.calculate(values, exact=not (check.abs_tol or check.rel_tol)))
    passed = all(close(number, actual, check) for number in chain) and unit == (check.units or "")
    return (
        passed,
        actual,
        expected,
        expression,
        citation,
        (
            "Approved calculation and explicit equality chain are consistent"
            if passed
            else "Calculation/equality chain or required units are inconsistent"
        ),
    )


def verify(question, answer, contexts):
    current = contexts[question.id]
    scores = []
    reports = []
    flags = ["MATH_GRADE_REVIEW_REQUIRED"]
    for criterion in question.criteria:
        rule = criterion.math_check
        points = None
        reason = "No local check is approved for this criterion"
        citations = []
        report = None
        if rule:
            try:
                if answer.status not in {AnswerStatus.ANSWERED, AnswerStatus.BLANK}:
                    raise ReviewNeeded("Answer remains unresolved")
                if set(current.flags) - SAFE_REVIEW_FLAGS:
                    raise ReviewNeeded("Source mapping/page review is unresolved")
                if answer.status == AnswerStatus.BLANK:
                    points = Decimal(0)
                    reason = "Explicitly confirmed blank answer"
                    report = MathVerification(
                        criterion_id=criterion.id, mode=rule.mode, outcome="fail", reason=reason
                    )
                else:
                    reference = {item.name: item.value for item in rule.inputs}
                    proof = [
                        VerificationInput(name=item.name, value=str(item.value))
                        for item in rule.inputs
                    ]
                    route = "reference"
                    reference_error = None
                    try:
                        result = check_route(rule, current, reference)
                    except (ReviewNeeded, MathExpressionError) as exc:
                        reference_error = exc
                        result = None
                    if (result is None or not result[0]) and any(
                        item.question_id for item in rule.inputs
                    ):
                        values, carried_proof = carried_inputs(rule, contexts)
                        try:
                            carried = check_route(rule, current, values)
                        except (ReviewNeeded, MathExpressionError):
                            if reference_error:
                                raise reference_error from None
                            carried = None
                        if carried and carried[0]:
                            result = carried
                            route = "follow_through"
                            proof = carried_proof
                            flags.append("FOLLOW_THROUGH_REVIEW_REQUIRED")
                    if result is None:
                        raise reference_error or ReviewNeeded("Calculation could not be verified")
                    passed, actual, expected, expression, citations, reason = result
                    points = criterion.max_points if passed else Decimal(0)
                    report = MathVerification(
                        criterion_id=criterion.id,
                        mode=rule.mode,
                        outcome="pass" if passed else "fail",
                        observed=str(actual) if actual is not None else None,
                        expected=str(expected) if expected is not None else None,
                        expression=expression,
                        reason=reason,
                        route=route,
                        inputs=proof,
                        evidence=citations,
                    )
            except (ReviewNeeded, MathExpressionError, KeyError) as exc:
                reason = (
                    str(exc) if not isinstance(exc, KeyError) else "Approved input is unavailable"
                )
                report = MathVerification(
                    criterion_id=criterion.id, mode=rule.mode, outcome="review", reason=reason
                )
                flags.append("MATH_CHECK_UNRESOLVED")
        else:
            flags.append("MATH_RULE_NOT_CONFIGURED")
        scores.append(
            CriterionScore(id=criterion.id, points=points, reason=reason, evidence=citations)
        )
        if report:
            reports.append(report)
    return GradeResult(
        question_id=question.id,
        answer_status=answer.status,
        criteria=scores,
        flags=list(dict.fromkeys(flags)),
        math_verification=reports,
    )


def cross_check(proposal, local, question):
    result = proposal.model_copy(deep=True)
    result.provider_proposal = [score.model_copy(deep=True) for score in proposal.criteria]
    result.math_verification = local.math_verification
    result.flags = list(dict.fromkeys([*result.flags, *local.flags]))
    checked = {c.id for c in question.criteria if c.math_check}
    local_scores = {score.id: score for score in local.criteria}
    for score in result.criteria:
        if score.id not in checked:
            continue
        verified = local_scores[score.id]
        if verified.points is None:
            score.points = None
            score.reason = verified.reason
        elif score.points is not None and score.points != verified.points:
            score.points = None
            score.reason = (
                f"Provider proposal conflicts with local check ({verified.points}); "
                "human resolution required"
            )
            result.flags.append("MATH_PROVIDER_CONFLICT")
    result.flags = list(dict.fromkeys(result.flags))
    return result
