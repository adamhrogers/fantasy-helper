"""Running totals over a matchup week, for the chart on the weekly overview (points leagues).

Code computes every point; the phone only draws the lines (ADR 0004). Each team's line is solid
where the points are banked (counted from box scores and each day's lineup) and dotted from the
last banked day to the end of the week (the projection for the games left). The first point is
the day before the week starts, at zero, so both lines begin at the origin.
"""

from datetime import date
from itertools import pairwise
from typing import Literal, Self

from pydantic import Field, model_validator

from fantasy_helper.domain._base import DomainModel


class TotalsPoint(DomainModel):
    """A team's running total at the end of one day."""

    day: date
    actual: float | None = None  # banked points through that day; None on days still to come
    projected: float | None = None  # banked plus projected points; None before the last banked day


class TeamTotals(DomainModel):
    name: str = Field(min_length=1)
    mine: bool  # the user's team (the other is the opponent)
    points: tuple[TotalsPoint, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _solid_then_dotted(self) -> Self:
        """Banked points run from the first day to the last banked day, with no gap; the dotted
        line starts exactly where the solid one ends and runs to the last day."""
        days = [p.day for p in self.points]
        if any(a >= b for a, b in pairwise(days)):
            raise ValueError("days must be in order, one point each")
        banked = sum(1 for p in self.points if p.actual is not None)
        if banked == 0 or any(p.actual is None for p in self.points[:banked]):
            raise ValueError("banked points must run from the first day without a gap")
        join = self.points[banked - 1]
        dotted = self.points[banked - 1 :]
        if any(p.projected is not None for p in self.points[: banked - 1]) or any(
            p.projected is None for p in dotted
        ):
            raise ValueError("the projection must run from the last banked day to the last day")
        if join.projected != join.actual:
            raise ValueError("the projection must start where the banked points end")
        return self


class RunningTotals(DomainModel):
    measure: Literal["points"] = "points"  # a categories league's per-category view comes later
    teams: tuple[TeamTotals, ...] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def _one_of_each_on_the_same_days(self) -> Self:
        if sum(t.mine for t in self.teams) != 1:
            raise ValueError("exactly one team is the user's")
        first, *rest = ([p.day for p in t.points] for t in self.teams)
        if any(days != first for days in rest):
            raise ValueError("both teams must be given for the same days")
        return self
