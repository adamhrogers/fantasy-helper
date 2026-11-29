"""A team's running points over a matchup week: banked so far, then projected to the end. Pure.

The first point is the day before the week starts, at zero, so every line begins at the origin.
Days before `from_day` are banked (counted from box scores and each day's lineup; a day with no
game adds nothing); `from_day` and later are projected, continuing from the banked total.
"""

from collections.abc import Mapping
from datetime import date, timedelta

from fantasy_helper.domain.totals import TotalsPoint


def running_totals(
    week_start: date,
    week_end: date,
    from_day: date,
    banked: Mapping[date, float],
    projected: Mapping[date, float],
) -> tuple[TotalsPoint, ...]:
    """The origin, then one point per day of the week. Totals are rounded the way the matchup
    card's are (banked to a hundredth, then every total to a tenth), so the chart's ends
    match the card's numbers. Only an exact rounding tie can still differ, because the card adds
    up the same points in another order."""
    one = timedelta(days=1)
    points = [TotalsPoint(day=week_start - one, actual=0.0)]
    banked_sum = total = 0.0
    day = week_start
    while day <= week_end:
        if day < from_day:
            banked_sum += banked.get(day, 0.0)
            total = round(banked_sum, 2)
            points.append(TotalsPoint(day=day, actual=round(total, 1)))
        else:
            total += projected.get(day, 0.0)
            points.append(TotalsPoint(day=day, projected=round(total, 1)))
        day += one
    # The dotted line starts where the solid one ends: the last banked day, or the origin.
    join = max(i for i, p in enumerate(points) if p.actual is not None)
    points[join] = points[join].model_copy(update={"projected": points[join].actual})
    return tuple(points)
