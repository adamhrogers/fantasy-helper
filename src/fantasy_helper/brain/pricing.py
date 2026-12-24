"""Dated model prices and the cost of one request (ADR 0040).

Prices are US dollars per million tokens, from Anthropic's pricing page as checked on
2026-12-24: global routing, standard speed, no batch. A model that has no entry here is never
called. Money is `Decimal` everywhere, and each token is priced once.
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, Decimal

PRICES_CHECKED_ON = date(2026, 12, 24)

_PER_MILLION = Decimal(1_000_000)
_MONEY_STEP = Decimal("0.000001")

# Haiku charges more for every token of a request whose total input is over this many tokens.
HAIKU_TIER_LIMIT = 100_000


@dataclass(frozen=True)
class Rates:
    """Dollars per million tokens."""

    input: Decimal
    cache_write_5m: Decimal
    cache_write_1h: Decimal
    cache_read: Decimal
    output: Decimal


@dataclass(frozen=True)
class TokenUsage:
    """What one request used. `input_tokens` is the uncached part only, so adding the cache
    fields gives the request's total input and no token is counted twice."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0

    @property
    def total_input_tokens(self) -> int:
        return (
            self.input_tokens
            + self.cache_read_tokens
            + self.cache_write_5m_tokens
            + self.cache_write_1h_tokens
        )


def _rates(i: str, w5: str, w1: str, r: str, o: str) -> Rates:
    return Rates(Decimal(i), Decimal(w5), Decimal(w1), Decimal(r), Decimal(o))


# The 5.5 models cost the same as 5.6 and stay priced, so FH_BRAIN_MODEL can still name them.
_FLAT: dict[str, Rates] = {
    "claude-opus-5-6": _rates("4", "5", "8", "0.20", "20"),
    "claude-sonnet-5-6": _rates("2", "2.50", "4", "0.10", "10"),
    "claude-opus-5-5": _rates("4", "5", "8", "0.20", "20"),
    "claude-sonnet-5-5": _rates("2", "2.50", "4", "0.10", "10"),
}
_HAIKU = "claude-haiku-5-5"
_HAIKU_LOW = _rates("0.10", "0.125", "0.20", "0.01", "0.50")
_HAIKU_HIGH = _rates("0.50", "0.625", "1", "0.05", "2.50")


def is_priced(model: str) -> bool:
    return model in _FLAT or model == _HAIKU


def rates_for(model: str, total_input_tokens: int) -> Rates | None:
    """The rates one request is billed at, or None for a model with no known price."""
    if model in _FLAT:
        return _FLAT[model]
    if model == _HAIKU:
        return _HAIKU_LOW if total_input_tokens <= HAIKU_TIER_LIMIT else _HAIKU_HIGH
    return None


def _round_up(amount: Decimal) -> Decimal:
    """Round up to a millionth of a dollar, so a rounded cost is never below the true one."""
    return amount.quantize(_MONEY_STEP, rounding=ROUND_CEILING)


def cost_of(model: str, usage: TokenUsage) -> Decimal | None:
    """The cost of one request, or None if the model has no price."""
    rates = rates_for(model, usage.total_input_tokens)
    if rates is None:
        return None
    total = (
        usage.input_tokens * rates.input
        + usage.cache_read_tokens * rates.cache_read
        + usage.cache_write_5m_tokens * rates.cache_write_5m
        + usage.cache_write_1h_tokens * rates.cache_write_1h
        + usage.output_tokens * rates.output
    ) / _PER_MILLION
    return _round_up(total)


def worst_case_cost(
    model: str, input_ceiling_tokens: int, max_output_tokens: int
) -> Decimal | None:
    """The most one request could cost: every input token at the dearest input rate (a one-hour
    cache write, though no cache settings are sent, in case the API caches anyway), at the tier
    its own input ceiling falls in, plus the full output allowance."""
    rates = rates_for(model, input_ceiling_tokens)
    if rates is None:
        return None
    dearest_input = max(rates.input, rates.cache_write_5m, rates.cache_write_1h, rates.cache_read)
    total = (input_ceiling_tokens * dearest_input + max_output_tokens * rates.output) / _PER_MILLION
    return _round_up(total)
