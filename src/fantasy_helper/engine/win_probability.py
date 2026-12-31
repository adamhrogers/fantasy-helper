"""Matchup win probability: a normal approximation over the sum of started games. Pure."""

import math
from collections.abc import Sequence

from fantasy_helper.engine.distributions import normal_cdf

LIKELY_SPREADS = 1.2816  # 8 in 10 of a normal's results are within this many spreads

# The spread of the games alone is too narrow: players counted as sure to play sit, and lineups
# change during the week. So it is widened by how far finals really land from the projection. These
# are where every league starts, measured on 35 finished matchups in a league of each kind, and
# each league's own finished matchups then move it (ADR 0070).
START_WIDENING = 1.3
LOCK_IN_START_WIDENING = 2.0
START_MATCHUPS = 35  # how many finished matchups the starting number counts as


def spread_widening(misses: Sequence[float], *, lock_in: bool) -> float:
    """What to multiply a week's spread by. `misses` has one number for each finished matchup in
    the league: its squared miss over the variance the games alone gave it (1 when that is right).
    """
    start = LOCK_IN_START_WIDENING if lock_in else START_WIDENING
    return math.sqrt((START_MATCHUPS * start**2 + sum(misses)) / (START_MATCHUPS + len(misses)))


def likely_range(mean: float, sd: float, banked: float | None = None) -> tuple[float, float]:
    """The final totals to expect 8 times in 10. Points already banked can't be lost."""
    reach = LIKELY_SPREADS * sd
    return (mean - reach if banked is None else max(mean - reach, banked)), mean + reach


def win_probability(my_mean: float, my_var: float, their_mean: float, their_var: float) -> float:
    """P(my total > theirs) with both totals about normal and independent."""
    spread = math.sqrt(max(my_var + their_var, 0.0))
    if spread == 0:
        return 1.0 if my_mean > their_mean else 0.0 if my_mean < their_mean else 0.5
    return normal_cdf((my_mean - their_mean) / spread)
