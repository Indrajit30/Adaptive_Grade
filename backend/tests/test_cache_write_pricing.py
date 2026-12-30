from copy import deepcopy
from decimal import Decimal

import pytest

from backend.app.providers.pricing import load_price


def usage():
    return {
        "input_tokens": 12000,
        "output_tokens": 100,
        "total_tokens": 12100,
        "input_tokens_details": {
            "cached_tokens": 4000,
            "cache_write_tokens": 7000,
            "cache_write_tokens_details": {"ttl_30m_tokens": 3000, "ttl_12h_tokens": 4000},
        },
    }


def test_cache_categories_are_exclusive_and_both_lifetimes_are_priced():
    price = load_price("gpt-6.2-sol")
    assert price.usage_cost(usage()) == Decimal("0.030900000")
    assert price.reservation(12000, 100) == Decimal("0.061000000")
    assert price.usage_cost(usage()) <= price.reservation(12000, 100)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda u: u["input_tokens_details"].update(cache_write_tokens=6000),
        lambda u: u["input_tokens_details"].update(cached_tokens=6000),
        lambda u: u["input_tokens_details"]["cache_write_tokens_details"].update(
            ttl_12h_tokens=None
        ),
        lambda u: u["input_tokens_details"]["cache_write_tokens_details"].update(
            ttl_future_tokens=1
        ),
        lambda u: u.update(total_tokens=12101),
        lambda u: u["input_tokens_details"].update(cache_write_tokens=False),
    ],
)
def test_inconsistent_unknown_or_malformed_usage_still_fails_closed(mutation):
    value = deepcopy(usage())
    mutation(value)
    with pytest.raises(ValueError):
        load_price("gpt-6.2-sol").usage_cost(value)


def test_writes_for_model_without_verified_rates_are_still_blocked():
    with pytest.raises(ValueError):
        load_price("gpt-5.4-mini").usage_cost(usage())


@pytest.mark.parametrize(
    ("model", "cost", "reservation"),
    [
        ("gpt-6-luna", "0.001565000", "0.003050000"),
        ("gpt-6.1-terra", "0.015450000", "0.030500000"),
    ],
)
def test_comparison_models_account_for_both_cache_write_lifetimes(model, cost, reservation):
    price = load_price(model)
    assert price.usage_cost(usage()) == Decimal(cost)
    assert price.reservation(12000, 100) == Decimal(reservation)
    assert price.usage_cost(usage()) <= price.reservation(12000, 100)
