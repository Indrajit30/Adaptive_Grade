import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path


def validate_cache_writes(details):
    """Zero-valued nested cache-write counters do not create an unpriced charge."""

    def zero_tree(value):
        if isinstance(value, dict):
            return all(zero_tree(child) for child in value.values())
        return type(value) is int and value == 0

    if not isinstance(details, dict):
        raise ValueError("Uncertain input token details")
    for key, value in details.items():
        # SDK dumps include None for optional fields absent from the API response.
        if "write" in key and value is not None and not zero_tree(value):
            raise ValueError("Unpriced cache write usage")


@dataclass(frozen=True)
class Price:
    model: str
    input_rate: Decimal
    cached_rate: Decimal
    output_rate: Decimal
    snapshot: dict

    def cost(
        self, inputs: int, outputs: int, cached: int = 0, writes_30m=0, writes_12h=0
    ) -> Decimal:
        counts = (inputs, outputs, cached, writes_30m, writes_12h)
        if any(type(count) is not int or count < 0 for count in counts):
            raise ValueError("Invalid provider usage")
        if cached + writes_30m + writes_12h > inputs:
            raise ValueError("Overlapping input token categories")
        rates = self.snapshot.get("cache_write_per_million", {})
        if (writes_30m and "30m" not in rates) or (writes_12h and "12h" not in rates):
            raise ValueError("Unpriced cache writes")
        value = (
            (inputs - cached - writes_30m - writes_12h) * self.input_rate
            + cached * self.cached_rate
            + writes_30m * Decimal(rates.get("30m", "0"))
            + writes_12h * Decimal(rates.get("12h", "0"))
            + outputs * self.output_rate
        ) / Decimal(1000000)
        return value.quantize(Decimal("0.000000001"), rounding=ROUND_CEILING)

    def reservation(self, inputs, outputs):
        maximum = max(
            self.input_rate,
            self.cached_rate,
            *(Decimal(rate) for rate in self.snapshot.get("cache_write_per_million", {}).values()),
        )
        return ((inputs * maximum + outputs * self.output_rate) / Decimal(1000000)).quantize(
            Decimal("0.000000001"), rounding=ROUND_CEILING
        )

    def usage_cost(self, usage):
        if any(
            type(usage[key]) is not int or usage[key] < 0
            for key in ("total_tokens", "input_tokens", "output_tokens")
        ):
            raise ValueError("Invalid token usage")
        if usage["total_tokens"] != usage["input_tokens"] + usage["output_tokens"]:
            raise ValueError("Inconsistent token usage")
        details = usage.get("input_tokens_details") or {}
        if not isinstance(details, dict):
            raise ValueError("Invalid token details")
        writes = details.get("cache_write_tokens")
        writes = 0 if writes is None else writes
        lifetimes = details.get("cache_write_tokens_details")
        lifetimes = {} if lifetimes is None else lifetimes
        if not isinstance(lifetimes, dict):
            raise ValueError("Invalid cache lifetimes")
        known = {"ttl_30m_tokens", "ttl_12h_tokens"}
        if any(key not in known and value not in (0, None) for key, value in lifetimes.items()):
            raise ValueError("Unknown cache lifetime")
        short, long = lifetimes.get("ttl_30m_tokens", 0), lifetimes.get("ttl_12h_tokens", 0)
        if any(type(count) is not int or count < 0 for count in (writes, short, long)):
            raise ValueError("Invalid write counters")
        if writes != short + long:
            raise ValueError("Cache write counters do not sum")
        unknown = {
            key: value
            for key, value in details.items()
            if key not in {"cache_write_tokens", "cache_write_tokens_details"}
        }
        validate_cache_writes(unknown)
        return self.cost(
            usage["input_tokens"],
            usage["output_tokens"],
            details.get("cached_tokens", 0),
            short,
            long,
        )


def load_price(model: str, *, today: date | None = None) -> Price:
    catalog = json.loads(Path(__file__).with_name("pricing.json").read_text())
    now = today or datetime.now(UTC).date()
    if (
        not date.fromisoformat(catalog["verified_at"])
        <= now
        <= date.fromisoformat(catalog["valid_until"])
    ):
        raise ValueError("Review the provider pricing catalog before enabling live calls")
    if model not in catalog["models"]:
        raise ValueError("Model has no verified pricing entry; live grading is unavailable")
    rates = catalog["models"][model]
    return Price(
        model,
        Decimal(rates["input_per_million"]),
        Decimal(rates["cached_input_per_million"]),
        Decimal(rates["output_per_million"]),
        {key: value for key, value in catalog.items() if key != "models"}
        | {"model": model, **rates},
    )


def load_vision_price(model: str):
    price = load_price(model)
    vision = price.snapshot.get("vision")
    if vision and vision.get("reservation_method") == "input_token_count":
        if vision.get("max_input_tokens") != 250000 or vision.get("detail") != "original":
            raise ValueError("Invalid counted-image pricing contract")
        return price
    if not vision or vision.get("detail") != "original" or vision.get("patch_size") != 32:
        raise ValueError("Model has no verified image-token contract")
    return price


def image_token_bound(price, width: int, height: int) -> int:
    vision = price.snapshot["vision"]
    if min(width, height) <= 0 or max(width, height) > vision["max_dimension"]:
        raise ValueError("Image dimensions exceed the verified model limits")
    patches = ((width + 31) // 32) * ((height + 31) // 32)
    if patches > vision["max_patches"]:
        raise ValueError("Image exceeds the verified patch limit")
    # No API resizing is expected for these original-detail inputs. Allow billing rounding.
    return (
        int(
            (Decimal(patches) * Decimal(vision["multiplier"])).to_integral_value(
                rounding=ROUND_CEILING
            )
        )
        + 2
    )
