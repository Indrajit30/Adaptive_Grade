"""Durable, explicitly authorized draft requests; no automatic retry or rubric approval."""

from datetime import UTC, datetime

from sqlalchemy import select

from backend.app.models import ProviderCall, RubricAIRequest
from backend.app.providers import rubric_drafter
from backend.app.services import budget, rubric_imports
from backend.app.services import workflow as flow
from backend.app.services.documents import original_bytes


def access(session, actor, identifier):
    row = flow.scoped(session, actor, RubricAIRequest, identifier)
    rubric_imports.access(session, actor, row.import_id)
    return row


def saved_proposal(session, actor, row):
    if row.proposal:
        return row.proposal
    # Ledger completion survives a failed main transaction; expose it without redispatch.
    call = session.scalar(
        select(ProviderCall).where(
            ProviderCall.tenant_id == actor.tenant_id, ProviderCall.rubric_request_id == row.id
        )
    )
    return call.result if call and call.status == "SUCCEEDED" else None


def view(session, actor, row):
    proposal = saved_proposal(session, actor, row)
    costs = budget.totals(session, actor.tenant_id, rubric_request_id=row.id)
    return {
        "id": str(row.id),
        "import_id": str(row.import_id),
        "model": row.model,
        "status": "RECOVERABLE" if proposal and row.status != "COMPLETED" else row.status,
        "proposal": proposal,
        "error_code": row.error_code,
        "spend_cap_usd": str(row.spend_cap_usd),
        **costs,
    }


def create(session, actor, import_id, data):
    source = rubric_imports.access(session, actor, import_id)
    assignment = flow.assignment_access(
        session, actor, source.assignment_id, write=True, instructor=True
    )
    fingerprint = flow.digest(
        {"request": data.model_dump(mode="json"), "sha256": source.request_hash}
    )
    old = session.scalar(
        select(RubricAIRequest).where(
            RubricAIRequest.tenant_id == actor.tenant_id,
            RubricAIRequest.import_id == source.id,
            RubricAIRequest.idempotency_key == data.idempotency_key,
        )
    )
    if old:
        if old.request_hash != fingerprint:
            raise flow.WorkflowError(409, "Idempotency key was used for different drafting options")
        return view(session, actor, old)
    settings = flow.get_settings()
    if not settings.live_api_enabled or settings.llm_provider != "openai":
        raise flow.WorkflowError(409, "Paid AI drafting is disabled on this server")
    if not data.allow_live or not data.content_authorized:
        raise flow.WorkflowError(
            422, "Explicit paid-use and material-authorization acknowledgements are required"
        )
    if data.spend_cap_usd > min(assignment.budget_limit_usd, settings.run_budget_usd):
        raise flow.WorkflowError(422, "Drafting cap exceeds the assignment or server request limit")
    original_bytes(session, actor, source)
    extraction, maximum = source.extraction, assignment.max_points
    request = RubricAIRequest(
        tenant_id=actor.tenant_id,
        import_id=source.id,
        requested_by=actor.user_id,
        idempotency_key=data.idempotency_key,
        request_hash=fingerprint,
        model=settings.openai_model,
        spend_cap_usd=data.spend_cap_usd,
    )
    session.add(request)
    session.flush()
    identifier = request.id
    flow.audit(
        session,
        actor,
        "rubric_ai.started",
        identifier,
        "Instructor authorized a paid draft request; content authorization acknowledged",
        cap=str(data.spend_cap_usd),
        prompt_version=rubric_drafter.PROMPT_VERSION,
    )
    session.commit()  # Persist ownership before the independent ledger can reserve/charge.
    try:
        proposal, error = rubric_drafter.generate(
            engine=session.get_bind().engine,
            tenant_id=actor.tenant_id,
            request_id=identifier,
            cap=data.spend_cap_usd,
            settings=settings,
            extraction=extraction,
            maximum=maximum,
        )
    except Exception:
        # Do not leak provider responses or key-bearing exceptions. Existing holds remain.
        proposal, error = None, "DRAFT_REQUEST_ERROR"
    row = session.get(RubricAIRequest, identifier)
    row.proposal, row.error_code = proposal, error
    row.status = "FAILED" if error else "COMPLETED"
    row.finished_at = datetime.now(UTC)
    flow.audit(
        session,
        actor,
        "rubric_ai.finished",
        identifier,
        "Draft request finished; rubric approval remains a separate human action",
        status=row.status,
        error_code=error,
    )
    session.commit()
    return view(session, actor, row)


def validate_link(session, actor, source, *, approving=False):
    if source.ai_request_id is None:
        if source.gap_resolutions:
            raise flow.WorkflowError(422, "Gap resolutions require an AI proposal")
        return
    row = access(session, actor, source.ai_request_id)
    proposal = saved_proposal(session, actor, row)
    if row.import_id != source.document_id or proposal is None:
        raise flow.WorkflowError(
            422, "AI proposal does not match the marking scheme or is unavailable"
        )
    known = {g["id"] for g in proposal["gaps"]}
    if not set(source.gap_resolutions).issubset(known):
        raise flow.WorkflowError(422, "Unknown AI review item")
    if any(not 3 <= len(reason.strip()) <= 2000 for reason in source.gap_resolutions.values()):
        raise flow.WorkflowError(
            422, "Record a resolution of 3–2000 characters for each reviewed item"
        )
    if approving and set(source.gap_resolutions) != known:
        raise flow.WorkflowError(422, "Resolve every AI review item before approving this rubric")
