"""Durable reservations on an independent connection survive grading rollbacks."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import case, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models import (
    BudgetAccount,
    ProviderCall,
    RecognitionJob,
    Run,
    TranscriptionRequest,
)


class BudgetExceeded(Exception):
    pass


def effective_cost():
    return case(
        (ProviderCall.usage_cost_usd.is_not(None), ProviderCall.usage_cost_usd),
        else_=ProviderCall.reserved_usd,
    )


def reserve(
    engine,
    *,
    tenant_id: UUID,
    run_id: UUID | None = None,
    rubric_request_id: UUID | None = None,
    transcription_request_id: UUID | None = None,
    run_cap: Decimal,
    monthly_cap: Decimal,
    amount: Decimal,
    model: str,
    prompt_version: str,
    input_hash: str,
    pricing: dict,
    expected_run_lease_token: UUID | None = None,
) -> UUID:
    owner = owner_filter(run_id, rubric_request_id, transcription_request_id)
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Invalid reservation")
    with Session(engine) as session:
        if engine.dialect.name == "sqlite":
            session.execute(text("BEGIN IMMEDIATE"))
        account = session.scalar(select(BudgetAccount).where(BudgetAccount.tenant_id == tenant_id))
        if account is None:
            try:
                with session.begin_nested():
                    session.add(BudgetAccount(tenant_id=tenant_id))
                    session.flush()
            except IntegrityError:
                pass  # Concurrent creation is serialized by the unique tenant key.
        session.scalar(
            select(BudgetAccount).where(BudgetAccount.tenant_id == tenant_id).with_for_update()
        )
        month = datetime.now(UTC).strftime("%Y-%m")
        if expected_run_lease_token is not None:
            run = session.scalar(
                select(Run).where(Run.tenant_id == tenant_id, Run.id == run_id).with_for_update()
            )
            expiry = run.lease_until if run else None
            if expiry and expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=UTC)
            if (
                run is None
                or run.status != "GRADING"
                or run.lease_token != expected_run_lease_token
                or not expiry
                or expiry <= datetime.now(UTC)
            ):
                raise BudgetExceeded("Visual grading worker authorization is no longer current")
        run_used = session.scalar(
            select(func.coalesce(func.sum(effective_cost()), 0)).where(
                ProviderCall.tenant_id == tenant_id,
                owner,
            )
        )
        monthly_used = session.scalar(
            select(func.coalesce(func.sum(effective_cost()), 0)).where(
                ProviderCall.tenant_id == tenant_id,
                (ProviderCall.billing_month == month)
                | ProviderCall.status.in_(["RESERVED", "UNCERTAIN"]),
            )
        )
        if run_used + amount > run_cap or monthly_used + amount > monthly_cap:
            raise BudgetExceeded("Budget cap would be exceeded")
        if transcription_request_id is not None:
            reserve_paper_budget(session, tenant_id, transcription_request_id, amount)
        row = ProviderCall(
            tenant_id=tenant_id,
            run_id=run_id,
            rubric_request_id=rubric_request_id,
            transcription_request_id=transcription_request_id,
            billing_month=month,
            model=model,
            prompt_version=prompt_version,
            input_hash=input_hash,
            pricing=pricing,
            reserved_usd=amount,
        )
        session.add(row)
        session.commit()
        return row.id


def reserve_paper_budget(session, tenant_id, request_id, amount):
    """Under the shared account lock, also fence the lease and cap the entire paper.

    This second check is atomic across different request owners. An expired worker cannot
    overbook the paper cap even if another worker has already progressed to a new tier.
    Manual region requests retain their existing individual accounting behavior.
    """
    request = session.get(TranscriptionRequest, request_id)
    if request is None or request.tenant_id != tenant_id:
        raise BudgetExceeded("Transcription budget owner is unavailable")
    identifier = request.crop_metadata.get("job_id")
    if not identifier:
        return
    job = session.scalar(
        select(RecognitionJob)
        .where(RecognitionJob.tenant_id == tenant_id, RecognitionJob.id == UUID(identifier))
        .with_for_update()
    )
    expiry = job.lease_until if job else None
    if expiry and expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    if (
        job is None
        or job.document_id != request.document_id
        or job.status != "PROCESSING"
        or str(job.lease_token) != request.crop_metadata.get("lease_token")
        or not expiry
        or expiry <= datetime.now(UTC)
    ):
        raise BudgetExceeded("Paper reading authorization is no longer current")
    used = session.scalar(
        select(func.coalesce(func.sum(effective_cost()), 0))
        .join(
            TranscriptionRequest, ProviderCall.transcription_request_id == TranscriptionRequest.id
        )
        .where(
            ProviderCall.tenant_id == tenant_id,
            TranscriptionRequest.tenant_id == tenant_id,
            TranscriptionRequest.crop_metadata["job_id"].as_string() == identifier,
        )
    )
    if used + amount > job.spend_cap_usd:
        raise BudgetExceeded("Paper reading cap would be exceeded")


def finish(
    engine,
    identifier: UUID,
    *,
    usage_cost: Decimal | None,
    usage: dict | None,
    request_id: str | None,
    response_id: str | None,
    response_model: str | None,
    result: dict | None,
    error_code: str | None,
):
    with Session(engine) as session:
        row = session.scalar(
            select(ProviderCall).where(ProviderCall.id == identifier).with_for_update()
        )
        if row is None or row.status != "RESERVED":
            raise ValueError("Reservation is missing or already finished")
        session.scalar(
            select(BudgetAccount).where(BudgetAccount.tenant_id == row.tenant_id).with_for_update()
        )
        row.status = "UNCERTAIN" if usage_cost is None else "FAILED" if error_code else "SUCCEEDED"
        row.usage_cost_usd, row.usage = usage_cost, usage
        row.request_id, row.response_id, row.response_model = (
            request_id,
            response_id,
            response_model,
        )
        row.result, row.error_code, row.finished_at = result, error_code, datetime.now(UTC)
        session.commit()


def owner_filter(run_id=None, rubric_request_id=None, transcription_request_id=None):
    owners = [
        (ProviderCall.run_id, run_id),
        (ProviderCall.rubric_request_id, rubric_request_id),
        (ProviderCall.transcription_request_id, transcription_request_id),
    ]
    present = [(column, identifier) for column, identifier in owners if identifier is not None]
    if len(present) != 1:
        raise ValueError("Costs require exactly one owner")
    return present[0][0] == present[0][1]


def totals(
    session, tenant_id, run_id=None, *, rubric_request_id=None, transcription_request_id=None
) -> dict:
    owner = owner_filter(run_id, rubric_request_id, transcription_request_id)
    rows = list(
        session.scalars(
            select(ProviderCall).where(
                ProviderCall.tenant_id == tenant_id,
                owner,
            )
        )
    )
    uncertain = sum(row.usage_cost_usd is None for row in rows)
    known = sum((row.usage_cost_usd or Decimal(0) for row in rows), Decimal(0))
    held = sum((row.reserved_usd for row in rows if row.usage_cost_usd is None), Decimal(0))
    return {
        "actual_cost_usd": None if uncertain else str(known.quantize(Decimal("0.000000001"))),
        "reserved_cost_usd": str(held),
        "unreconciled_calls": uncertain,
        "provider_call_count": len(rows),
        "cost_basis": "token_usage_estimate",
        "calls": [
            {
                "id": str(row.id),
                "model": row.response_model or row.model,
                "status": row.status,
                "usage": row.usage,
                "usage_cost_usd": str(row.usage_cost_usd)
                if row.usage_cost_usd is not None
                else None,
                "reserved_usd": str(row.reserved_usd),
                "error_code": row.error_code,
                "pricing_version": row.pricing["version"],
            }
            for row in rows
        ],
    }
