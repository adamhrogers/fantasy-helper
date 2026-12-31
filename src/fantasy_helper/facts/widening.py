"""How wide a league's matchup forecasts should be, from its own finished weeks (ADR 0070)."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date

from sqlalchemy.orm import Session

from fantasy_helper.domain.league import League, Platform
from fantasy_helper.engine.win_probability import spread_widening
from fantasy_helper.storage.repositories import league_data, team_forecasts
from fantasy_helper.storage.tables import TeamForecastRow

# A matchup forecast on fewer mornings than this doesn't count. Late in a week little is left to
# play, so the forecast spread is tiny, and one surprise would outweigh whole weeks.
MIN_MORNINGS = 4
Finals = Mapping[tuple[int, str], float]  # (period, team): its points


def measured_widening(
    session: Session, league: League, period: int, today: date, *, lock_in: bool
) -> float:
    """Only mornings before today count, so every run of a day gives the same number."""
    rows = team_forecasts.before(session, league.id, today)
    finals = (
        league_data.weekly_finals(session, league.id)
        if league.platform is Platform.SLEEPER
        else league_data.platform_finals(session, league.id, period)
    )
    return spread_widening(misses([r for r in rows if r.period < period], finals), lock_in=lock_in)


def misses(rows: Sequence[TeamForecastRow], finals: Finals) -> list[float]:
    """For each finished matchup, over its mornings: how far the final margin was from the
    projected one, squared, over the variance the forecasts gave it. Left out: a matchup without
    both finals (0 means there is none), and one forecast on fewer than MIN_MORNINGS mornings or
    with no spread."""
    mornings = {(r.for_date, r.team_external_id): r for r in rows}
    totals: dict[tuple[int, str, str], list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for row in rows:
        team, opponent = row.team_external_id, row.opponent_external_id
        other = mornings.get((row.for_date, opponent))
        if team > opponent or other is None:  # each matchup once
            continue
        mine, theirs = finals.get((row.period, team)), finals.get((row.period, opponent))
        if not mine or not theirs or mine < 0 or theirs < 0:
            continue
        total = totals[row.period, team, opponent]
        total[0] += ((mine - theirs) - (row.points - other.points)) ** 2
        total[1] += row.variance + other.variance
        total[2] += 1
    return [
        missed / variance
        for missed, variance, seen in totals.values()
        if variance > 0 and seen >= MIN_MORNINGS
    ]
