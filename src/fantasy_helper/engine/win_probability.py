"""Matchup win probability: a normal approximation over the sum of started games. Pure."""

import math

from fantasy_helper.engine.distributions import normal_cdf

# How many spreads from the projection hold 8 finals in 10. Measured on seven finished weeks
# (ADR 0066), because the spread itself is too narrow: it would be 1.28 if it were right.
LIKELY_SPREADS = 1.7
LOCK_IN_LIKELY_SPREADS = 2.4


def likely_range(
    mean: float, sd: float, banked: float | None = None, *, lock_in: bool = False
) -> tuple[float, float]:
    """The final totals to expect 8 times in 10. Points already banked can't be lost."""
    reach = (LOCK_IN_LIKELY_SPREADS if lock_in else LIKELY_SPREADS) * sd
    return (mean - reach if banked is None else max(mean - reach, banked)), mean + reach


def win_probability(my_mean: float, my_var: float, their_mean: float, their_var: float) -> float:
    """P(my total > theirs) with both totals about normal and independent."""
    spread = math.sqrt(max(my_var + their_var, 0.0))
    if spread == 0:
        return 1.0 if my_mean > their_mean else 0.0 if my_mean < their_mean else 0.5
    return normal_cdf((my_mean - their_mean) / spread)
