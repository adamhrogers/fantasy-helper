from decimal import Decimal

import pytest

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.pricing import (
    HAIKU_TIER_LIMIT,
    TokenUsage,
    cost_of,
    is_priced,
    rates_for,
    worst_case_cost,
)

M = 1_000_000


def test_sonnet_prices_each_kind_of_token_once() -> None:
    for usage, expected in [
        (TokenUsage(M, 0), "2"),  # plain input
        (TokenUsage(0, 0, cache_read_tokens=M), "0.10"),
        (TokenUsage(0, 0, cache_write_5m_tokens=M), "2.50"),
        (TokenUsage(0, 0, cache_write_1h_tokens=M), "4"),
        (TokenUsage(0, M), "10"),
    ]:
        assert cost_of("claude-sonnet-5-6", usage) == Decimal(expected)


def test_opus_prices() -> None:
    for usage, expected in [
        (TokenUsage(M, 0), "4"),
        (TokenUsage(0, 0, cache_read_tokens=M), "0.20"),
        (TokenUsage(0, 0, cache_write_5m_tokens=M), "5"),
        (TokenUsage(0, 0, cache_write_1h_tokens=M), "8"),
        (TokenUsage(0, M), "20"),
    ]:
        assert cost_of("claude-opus-5-6", usage) == Decimal(expected)


def test_the_5_5_models_stay_priced_at_the_same_rates() -> None:
    assert rates_for("claude-sonnet-5-5", M) == rates_for("claude-sonnet-5-6", M) is not None
    assert rates_for("claude-opus-5-5", M) == rates_for("claude-opus-5-6", M) is not None


def test_a_mixed_request_adds_up() -> None:
    usage = TokenUsage(
        1000, 500, cache_read_tokens=2000, cache_write_5m_tokens=300, cache_write_1h_tokens=200
    )
    # (1000*2 + 2000*0.10 + 300*2.50 + 200*4 + 500*10) / 1e6
    assert cost_of("claude-sonnet-5-6", usage) == Decimal("0.008750")


def test_haiku_low_tier_prices() -> None:
    # 100,000 tokens is the top of the low tier.
    for usage, expected in [
        (TokenUsage(100_000, 0), "0.010000"),
        (TokenUsage(0, 0, cache_read_tokens=100_000), "0.001000"),
        (TokenUsage(0, 0, cache_write_5m_tokens=100_000), "0.012500"),
        (TokenUsage(0, 0, cache_write_1h_tokens=100_000), "0.020000"),
        (TokenUsage(0, M), "0.500000"),
    ]:
        assert cost_of("claude-haiku-5-5", usage) == Decimal(expected)


def test_haiku_high_tier_prices() -> None:
    # Each case has more than 100,000 input tokens in total, so every token is at the high rate.
    for usage, expected in [
        (TokenUsage(200_000, 0), "0.100000"),
        (TokenUsage(0, 0, cache_read_tokens=200_000), "0.010000"),
        (TokenUsage(0, 0, cache_write_5m_tokens=200_000), "0.125000"),
        (TokenUsage(0, 0, cache_write_1h_tokens=200_000), "0.200000"),
        (TokenUsage(100_001, M), "2.550001"),
    ]:
        assert cost_of("claude-haiku-5-5", usage) == Decimal(expected)


def test_haiku_tier_edge_counts_all_input_tokens() -> None:
    at_limit = TokenUsage(HAIKU_TIER_LIMIT, 1000)
    over = TokenUsage(HAIKU_TIER_LIMIT + 1, 1000)
    assert rates_for("claude-haiku-5-5", at_limit.total_input_tokens).input == Decimal("0.10")  # type: ignore[union-attr]
    assert rates_for("claude-haiku-5-5", over.total_input_tokens).input == Decimal("0.50")  # type: ignore[union-attr]
    # Cache reads and writes count towards the threshold; then every token (output too) is dearer.
    split = TokenUsage(50_000, M, cache_read_tokens=30_000, cache_write_1h_tokens=20_001)
    assert split.total_input_tokens == HAIKU_TIER_LIMIT + 1
    expected = (
        50_000 * Decimal("0.50")
        + 30_000 * Decimal("0.05")
        + 20_001 * Decimal(1)
        + M * Decimal("2.50")
    ) / M
    assert cost_of("claude-haiku-5-5", split) == expected.quantize(Decimal("0.000001"))
    # One token fewer and it is the cheap tier for everything.
    split_low = TokenUsage(50_000, M, cache_read_tokens=30_000, cache_write_1h_tokens=20_000)
    assert cost_of("claude-haiku-5-5", split_low) == Decimal("0.509300")


def test_costs_round_up_to_a_millionth_of_a_dollar() -> None:
    # 1 token of Sonnet input is $0.000002 exactly; 1 cache read is $0.0000001, which rounds up.
    assert cost_of("claude-sonnet-5-6", TokenUsage(0, 0, cache_read_tokens=1)) == Decimal(
        "0.000001"
    )
    assert cost_of("claude-sonnet-5-6", TokenUsage(0, 0)) == Decimal("0.000000")
    assert isinstance(cost_of("claude-sonnet-5-6", TokenUsage(7, 3)), Decimal)


def test_a_model_with_no_price_is_not_priced() -> None:
    assert not is_priced("claude-unknown-9")
    assert cost_of("claude-unknown-9", TokenUsage(1, 1)) is None
    assert worst_case_cost("claude-unknown-9", 10, 10) is None
    assert is_priced("claude-sonnet-5-6")
    assert is_priced("claude-opus-5-6")
    assert is_priced("claude-haiku-5-5")


def test_worst_case_uses_the_tier_of_its_own_input_ceiling() -> None:
    low = worst_case_cost("claude-haiku-5-5", HAIKU_TIER_LIMIT, 16_000)
    high = worst_case_cost("claude-haiku-5-5", HAIKU_TIER_LIMIT + 1, 16_000)
    # All input at the dearest kind (a one-hour cache write, 0.20) plus the full output allowance.
    assert low == Decimal("0.028000")  # 100000*0.20 + 16000*0.50 per million
    assert high is not None
    assert high > Decimal("0.05")
    # Sonnet: 20000 input at its dearest rate (a one-hour write, 4.00) + 16000 output at 10.00.
    assert worst_case_cost("claude-sonnet-5-6", 20_000, 16_000) == Decimal("0.240000")


def test_worst_case_covers_cache_writes_at_their_own_rate() -> None:
    """Whatever mix of input, cache reads and writes the API reports for the same tokens, it can't
    cost more than the reservation."""
    for model in ("claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5"):
        worst = worst_case_cost(model, 5_000, 16_000)
        assert worst is not None
        for usage in (
            TokenUsage(5_000, 16_000),
            TokenUsage(0, 16_000, cache_read_tokens=5_000),
            TokenUsage(0, 16_000, cache_write_5m_tokens=5_000),
            TokenUsage(0, 16_000, cache_write_1h_tokens=5_000),
        ):
            cost = cost_of(model, usage)
            assert cost is not None
            assert cost <= worst, (model, usage)


def test_budget_reserves_and_settles() -> None:
    budget = Budget(Decimal("1.00"))
    assert budget.can_reserve(Decimal("1.00"))
    budget.reserve(Decimal("0.60"))
    assert not budget.can_reserve(Decimal("0.50"))
    budget.settle(Decimal("0.60"), Decimal("0.10"))
    assert budget.spent == Decimal("0.10")
    assert budget.committed == Decimal("0.10")
    assert budget.can_reserve(Decimal("0.90"))
    assert not budget.can_reserve(Decimal("0.91"))


def test_budget_refuses_an_over_limit_reservation() -> None:
    budget = Budget(Decimal("0.50"))
    with pytest.raises(ValueError, match="limit"):
        budget.reserve(Decimal("0.51"))


@pytest.mark.parametrize("limit", ["0", "-1"])
def test_budget_limit_must_be_positive(limit: str) -> None:
    with pytest.raises(ValueError, match="more than zero"):
        Budget(Decimal(limit))


def test_earlier_spending_counts_against_the_limit() -> None:
    budget = Budget(Decimal("1.00"), already_spent=Decimal("0.70"))
    assert budget.spent == Decimal("0.70")
    assert budget.can_reserve(Decimal("0.30"))
    assert not budget.can_reserve(Decimal("0.31"))
    with pytest.raises(ValueError, match="limit"):
        budget.reserve(Decimal("0.31"))


def test_earlier_spending_at_the_limit_leaves_nothing() -> None:
    assert not Budget(Decimal("1.00"), already_spent=Decimal("1.00")).can_reserve(Decimal("0.01"))


def test_earlier_spending_cannot_be_negative() -> None:
    with pytest.raises(ValueError, match="less than zero"):
        Budget(Decimal("1.00"), already_spent=Decimal("-0.01"))
