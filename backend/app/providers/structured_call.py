"""One bounded, schema-constrained call with durable shared-budget accounting."""

import base64
import hashlib
import json

from openai import APIConnectionError, APIStatusError, APITimeoutError
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import ProviderCall
from backend.app.providers import openai_grader
from backend.app.providers.pricing import (
    image_token_bound,
    load_price,
    load_vision_price,
)
from backend.app.services import budget


def call(
    *,
    engine,
    tenant_id,
    owner,
    cap,
    settings,
    model,
    prompt_version,
    system,
    payload,
    schema,
    convert,
    max_output_tokens=None,
    image=None,
    images=None,
    cache_compatible=False,
    cache_predicate=None,
    on_call=None,
    lease_token=None,
    schema_name="structured_proposal",
):
    if not settings.live_api_enabled or settings.llm_provider != "openai":
        return None, "LIVE_API_DISABLED"
    output_limit = max_output_tokens or settings.openai_max_output_tokens
    pictures = list(images or ([image] if image else []))
    if len(pictures) > 8 or sum(len(p["png"]) for p in pictures) > 24 * 1024**2:
        return None, "PROVIDER_INPUT_LIMIT"
    try:
        price = load_vision_price(model) if pictures else load_price(model)
        counted_images = bool(
            pictures
            and price.snapshot.get("vision", {}).get("reservation_method") == "input_token_count"
        )
        image_tokens = (
            0
            if counted_images
            else sum(image_token_bound(price, p["width"], p["height"]) for p in pictures)
        )
    except ValueError:
        return None, "PRICING_UNAVAILABLE"
    # Hash metadata, never log or persist the base64 image in diagnostic request data.
    image_metadata = [{k: v for k, v in p.items() if k != "png"} for p in pictures]
    if images is None:  # Preserve existing single-image cache fingerprints.
        image_metadata = image_metadata[0] if image_metadata else None
    serialized = json.dumps(
        {"instructions": system, "input": payload, "schema": schema, "image": image_metadata},
        ensure_ascii=False,
        sort_keys=True,
    )
    size = len(serialized.encode())
    if size > settings.openai_max_request_bytes:
        return None, "PROVIDER_INPUT_LIMIT"
    amount = price.reservation(size + 4096 + image_tokens, output_limit)
    fingerprint = hashlib.sha256(serialized.encode()).hexdigest()
    if images is not None:
        with Session(engine) as session:
            prior = session.scalar(
                select(ProviderCall)
                .where(
                    ProviderCall.tenant_id == tenant_id,
                    ProviderCall.run_id == owner.get("run_id"),
                    ProviderCall.input_hash == fingerprint,
                    ProviderCall.model == model,
                    ProviderCall.prompt_version == prompt_version,
                )
                .order_by(ProviderCall.created_at.desc())
                .limit(1)
            )
            if prior:
                if on_call:
                    on_call(prior.id, True)
                return (
                    (prior.result, None)
                    if prior.status == "SUCCEEDED"
                    else (None, prior.error_code or "PROVIDER_REQUEST_PENDING")
                )
    if cache_compatible:
        with Session(engine) as session:
            cached = session.scalars(
                select(ProviderCall)
                .where(
                    ProviderCall.tenant_id == tenant_id,
                    ProviderCall.input_hash == fingerprint,
                    ProviderCall.model == model,
                    ProviderCall.prompt_version == prompt_version,
                    ProviderCall.status == "SUCCEEDED",
                )
                .order_by(ProviderCall.created_at.desc())
            ).first()
            if (
                cached
                and cached.result
                and (cache_predicate is None or cache_predicate(cached.result))
            ):
                if on_call:
                    on_call(cached.id, True)
                return cached.result, None
    content = [{"type": "input_text", "text": json.dumps(payload, ensure_ascii=False)}]
    for index, picture in enumerate(pictures):
        if images is not None:
            content.append(
                {"type": "input_text", "text": f"Image source {picture.get('source_id', index)}"}
            )
        content.append(
            {
                "type": "input_image",
                "detail": "original",
                "image_url": "data:image/png;base64," + base64.b64encode(picture["png"]).decode(),
            }
        )
    counted_tokens = None
    if counted_images:
        counter = None
        try:
            counter = openai_grader.build_client(settings)
            counted_tokens = counter.responses.input_tokens.count(
                model=model,
                instructions=system,
                input=[{"role": "user", "content": content}],
                text={
                    "format": {
                        "type": "json_schema",
                        "name": schema_name,
                        "schema": schema,
                        "strict": True,
                    }
                },
                tools=[],
            ).input_tokens
            if (
                type(counted_tokens) is not int
                or not 0 < counted_tokens < price.snapshot["vision"]["max_input_tokens"]
            ):
                return None, "PROVIDER_INPUT_LIMIT"
            amount = price.reservation(counted_tokens + 4096, output_limit)
        except Exception:
            # Counting is free; without a valid complete count no paid call is authorized.
            return None, "INPUT_TOKEN_COUNT_FAILED"
        finally:
            if counter:
                counter.close()
    try:
        call_id = budget.reserve(
            engine,
            tenant_id=tenant_id,
            **owner,
            run_cap=cap,
            monthly_cap=settings.monthly_budget_usd,
            amount=amount,
            model=model,
            expected_run_lease_token=lease_token,
            prompt_version=prompt_version,
            input_hash=fingerprint,
            pricing={
                **price.snapshot,
                **(
                    {
                        "input_token_count": counted_tokens,
                        "reservation_method": "complete_input_count_plus_margin",
                    }
                    if counted_images
                    else {}
                ),
                **(
                    {
                        "operation_phase": payload.get("operation_phase", "grading"),
                        "image_token_reservation_bound": image_tokens,
                    }
                    if images is not None
                    else {}
                ),
            },
        )
    except budget.BudgetExceeded:
        return None, "BUDGET_LIMIT"
    if on_call:
        on_call(call_id, False)
    client = None
    try:
        client = openai_grader.build_client(settings)
        response = client.responses.create(
            model=model,
            instructions=system,
            input=[{"role": "user", "content": content if pictures else content[0]["text"]}],
            text={
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "schema": schema,
                    "strict": True,
                }
            },
            max_output_tokens=output_limit,
            tools=[],
            store=False,
            service_tier="default",
        )
    except Exception as exc:
        error = (
            "PROVIDER_TIMEOUT"
            if isinstance(exc, APITimeoutError)
            else "PROVIDER_CONNECTION"
            if isinstance(exc, APIConnectionError)
            else "PROVIDER_RATE_LIMIT"
            if isinstance(exc, APIStatusError) and exc.status_code == 429
            else "PROVIDER_ERROR"
        )
        budget.finish(
            engine,
            call_id,
            usage_cost=None,
            usage=None,
            request_id=getattr(exc, "request_id", None),
            response_id=None,
            response_model=None,
            result=None,
            error_code=error,
        )
        return None, error
    finally:
        if client:
            client.close()
    cost, usage, proposal, error = None, None, None, None
    try:
        usage = response.usage.model_dump() if response.usage else None
        if (
            not usage
            or usage["total_tokens"] != usage["input_tokens"] + usage["output_tokens"]
            or not isinstance(response.model, str)
            or (response.model != model and not response.model.startswith(model + "-"))
        ):
            raise ValueError("Uncertain usage/model")
        if counted_images and usage["input_tokens"] > 272000:
            raise ValueError("Usage exceeded verified short-context pricing")
        cost = price.usage_cost(usage)
    except (ValueError, TypeError, KeyError):
        pass
    if cost is None:
        error = "PROVIDER_USAGE_UNCERTAIN"
    elif response.status != "completed":
        error = "PROVIDER_INCOMPLETE"
    elif any(
        getattr(part, "type", None) == "refusal"
        for item in response.output
        for part in (getattr(item, "content", None) or [])
    ):
        error = "PROVIDER_REFUSAL"
    else:
        try:
            proposal = convert(response.output_text)
        except (ValidationError, ValueError, TypeError):
            error = "INVALID_PROVIDER_OUTPUT"
    if cost is not None and cost > amount:
        error, proposal = "COST_RESERVATION_EXCEEDED", None
    budget.finish(
        engine,
        call_id,
        usage_cost=cost,
        usage=usage,
        request_id=getattr(response, "_request_id", None),
        response_id=response.id,
        response_model=response.model,
        result=proposal,
        error_code=error,
    )
    return proposal, error
