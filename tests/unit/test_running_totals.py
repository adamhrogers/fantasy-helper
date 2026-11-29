"""The chart's running totals: hand-checked weeks, properties, and what the model refuses."""

from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from fantasy_helper.domain.totals import RunningTotals, TeamTotals, TotalsPoint
from fantasy_helper.engine.running_totals import running_totals

MON = date(2026, 11, 2)
SUN = date(2026, 11, 8)
DAY_BEFORE = date(2026, 11, 1)


def day(n: int) -> date:
    """Day n of the week, Monday being 1."""
    return MON + timedelta(days=n - 1)


def test_a_week_in_progress_is_solid_to_yesterday_then_dotted_to_sunday() -> None:
    # Report built on Thursday morning: Monday to Wednesday are banked (Tuesday had no game).
    points = running_totals(
        MON, SUN, day(4),
        banked={day(1): 44.0, day(3): 68.0},
        projected={day(4): 37.0, day(5): 20.0, day(7): 10.0},
    )  # fmt: skip
    assert [(p.day, p.actual, p.projected) for p in points] == [
        (DAY_BEFORE, 0.0, None),  # every line starts at zero, the day before the week
        (day(1), 44.0, None),
        (day(2), 44.0, None),  # a day without a game adds nothing
        (day(3), 112.0, 112.0),  # 44 + 68, and where the dotted line starts
        (day(4), None, 149.0),  # + 37
        (day(5), None, 169.0),
        (day(6), None, 169.0),
        (day(7), None, 179.0),
    ]


def test_a_monday_morning_has_only_the_origin_banked() -> None:
    points = running_totals(MON, SUN, MON, banked={}, projected={day(1): 90.0, day(2): 80.0})
    assert points[0] == TotalsPoint(day=DAY_BEFORE, actual=0.0, projected=0.0)
    assert [p.projected for p in points] == [0.0, 90.0, 170.0, 170.0, 170.0, 170.0, 170.0, 170.0]
    assert all(p.actual is None for p in points[1:])


def test_a_week_that_opens_on_tuesday_starts_on_monday() -> None:
    tuesday, sunday = date(2026, 10, 20), date(2026, 10, 25)
    points = running_totals(tuesday, sunday, tuesday, banked={}, projected={tuesday: 50.0})
    assert points[0].day == date(2026, 10, 19)
    assert [p.day for p in points][1:] == [tuesday + timedelta(days=i) for i in range(6)]


def test_a_finished_week_is_all_solid() -> None:
    points = running_totals(MON, SUN, SUN + timedelta(days=1), banked={day(2): 10.0}, projected={})
    assert points[-1].actual == 10.0
    assert points[-1].projected == 10.0
    assert all(p.projected is None for p in points[:-1])


def test_totals_are_rounded_to_a_tenth_without_drifting() -> None:
    points = running_totals(
        MON, SUN, day(8), banked={day(i): 0.04 for i in range(1, 8)}, projected={}
    )
    assert [p.actual for p in points][-1] == 0.3  # seven days of 0.04 add to 0.28, not 0.0
    assert points[1].actual == 0.0


@given(
    from_offset=st.integers(0, 6),
    banked=st.dictionaries(st.integers(1, 7), st.floats(-20, 200), max_size=7),
    projected=st.dictionaries(st.integers(1, 7), st.floats(0, 200), max_size=7),
)
def test_every_series_is_one_the_model_accepts(
    from_offset: int, banked: dict[int, float], projected: dict[int, float]
) -> None:
    from_day = day(1 + from_offset)
    points = running_totals(
        MON, SUN, from_day,
        banked={day(d): v for d, v in banked.items() if day(d) < from_day},
        projected={day(d): v for d, v in projected.items() if day(d) >= from_day},
    )  # fmt: skip
    TeamTotals(name="Team", mine=True, points=points)  # its own checks: solid, then dotted
    assert len(points) == 8
    # The dotted line ends at banked plus everything projected, to within rounding: a
    # hundredth for the banked points (0.005 at most), then a tenth (0.05 at most).
    expected = sum(v for d, v in banked.items() if day(d) < from_day) + sum(
        v for d, v in projected.items() if day(d) >= from_day
    )
    assert points[-1].projected == pytest.approx(expected, abs=0.0551)


def line(name: str, mine: bool, *points: TotalsPoint) -> TeamTotals:
    return TeamTotals(name=name, mine=mine, points=points)


def test_the_model_refuses_a_solid_line_with_a_gap() -> None:
    with pytest.raises(ValidationError, match="without a gap"):
        line(
            "A", True,
            TotalsPoint(day=day(1), actual=0.0),
            TotalsPoint(day=day(2), projected=5.0),
            TotalsPoint(day=day(3), actual=9.0, projected=9.0),
        )  # fmt: skip


def test_the_model_refuses_a_dotted_line_that_does_not_start_where_the_solid_one_ends() -> None:
    with pytest.raises(ValidationError, match="start where"):
        line(
            "A", True,
            TotalsPoint(day=day(1), actual=0.0, projected=1.0),
            TotalsPoint(day=day(2), projected=5.0),
        )  # fmt: skip
    with pytest.raises(ValidationError, match="last banked day to the last day"):
        line("A", True, TotalsPoint(day=day(1), actual=0.0), TotalsPoint(day=day(2)))


def test_the_model_refuses_days_out_of_order_and_unmatched_teams() -> None:
    with pytest.raises(ValidationError, match="in order"):
        line(
            "A", True,
            TotalsPoint(day=day(2), actual=0.0, projected=0.0),
            TotalsPoint(day=day(1), projected=1.0),
        )  # fmt: skip
    one = TotalsPoint(day=day(1), actual=0.0, projected=0.0)
    other = TotalsPoint(day=day(2), actual=0.0, projected=0.0)
    with pytest.raises(ValidationError, match="same days"):
        RunningTotals(teams=(line("A", True, one), line("B", False, other)))
    with pytest.raises(ValidationError, match="exactly one"):
        RunningTotals(teams=(line("A", True, one), line("B", True, one)))
    with pytest.raises(ValidationError, match="exactly one"):
        RunningTotals(teams=(line("A", False, one), line("B", False, one)))


def test_totals_are_rounded_the_way_the_cards_are() -> None:
    # These add up to 193.45000000000002, which rounds straight to 193.5. The card rounds to a
    # hundredth first (193.45) and then to a tenth (193.4), so the chart does too.
    days = {day(1): 69.9, day(2): 69.9, day(3): 53.65}
    points = running_totals(MON, SUN, day(4), banked=days, projected={day(4): 32.02})
    assert [p.actual for p in points[:4]] == [0.0, 69.9, 139.8, 193.4]
    # The projection carries on from 193.45, not from the rounded 193.4 (which would give 225.4).
    assert points[4].projected == 225.5
