"""The weekly overview's cards, from a hand-built FactSheet (no database)."""

from datetime import UTC, date, datetime
from uuid import uuid4

from fantasy_helper.domain.facts import (
    FactAdds,
    FactDay,
    FactMatchup,
    FactPlayer,
    FactSheet,
    FactTotalCheck,
    SheetKind,
)
from fantasy_helper.domain.recommendations import CallType
from fantasy_helper.domain.reports import CardKind
from fantasy_helper.domain.totals import RunningTotals, TeamTotals, TotalsPoint
from fantasy_helper.engine.distributions import blended_mean
from fantasy_helper.reports.weekly import weekly_report
from tests.unit.test_domain import make_recommendation

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)


def sheet(from_day: date, win: float | None) -> FactSheet:
    return FactSheet(
        league_id=uuid4(), kind=SheetKind.WEEKLY, week=3, from_day=from_day, as_of=NOW,
        settings_version=1, points_league=True, games=30, startable=26,
        days=(FactDay(day=date(2026, 11, 2), games=9, started=8, slots=10),),
        matchup=FactMatchup(opponent="Rival", my_points=1050, my_sd=80, their_points=980,
                            their_sd=75, win_probability=win),
        my_players=(
            FactPlayer(player_id=uuid4(), name="Bench Guy", slot="BENCH", games=3, started=1,
                       per_game=12.0, value_over_replacement=-4.5),
            FactPlayer(player_id=uuid4(), name="Hurt Star", slot="IR", games=0, started=0,
                       per_game=0.0, value_over_replacement=-30.0),
        ),
    )  # fmt: skip


def test_a_whole_week_overview() -> None:
    report = weekly_report(sheet(date(2026, 11, 2), 0.74), [], user_id=uuid4(), generated_at=NOW)
    matchup, games, below = report.cards
    assert matchup.kind is CardKind.MATCHUP
    assert matchup.title == "Week 3 vs Rival: 74% to win"
    assert games.body == "26 of your 30 games fit a starting slot."  # no add limit: nothing said
    assert games.items == ("Mon: 8 of 10 slots, 1 on the bench",)
    assert below.items == ("Bench Guy: -4.5 a game",)  # IR players aren't judged
    assert matchup.body == "Projected for Mon Nov 2 to Sunday."
    assert matchup.items == ("Projected: you 1050 (± 80), Rival 980 (± 75)",)


def test_mid_week_with_points_banked() -> None:
    s = sheet(date(2026, 11, 5), 0.21)
    m = s.matchup
    assert m is not None
    so_far = m.model_copy(update={"my_banked": 512.0, "their_banked": 560.0})
    banked = s.model_copy(update={"matchup": so_far})
    card = weekly_report(banked, [], user_id=uuid4(), generated_at=NOW).cards[0]
    assert card.title == "Week 3 vs Rival: 21% to win"
    assert card.body == "Thu Nov 5 to Sunday still to play."
    assert card.items == (
        "So far: you 512, Rival 560",
        "Projected final: you 1050 (± 80), Rival 980 (± 75)",
    )


def test_mid_week_says_so_instead_of_guessing() -> None:
    report = weekly_report(sheet(date(2026, 11, 5), None), [], user_id=uuid4(), generated_at=NOW)
    assert report.cards[0].title == "Week 3 vs Rival: rest of the week"
    assert "no win probability" in report.cards[0].body
    # Daily lineups: the missing piece is a stored lineup, not locks.
    assert "the finished days' lineups can't be counted" in report.cards[0].body
    locked = weekly_report(
        sheet(date(2026, 11, 5), None), [], user_id=uuid4(), generated_at=NOW, lock_in=True
    )
    # Taps make the opponent's locks known (ADR 0037): a lock-in league isn't told locks are
    # invisible; it still says there's no win probability when the sheet has none.
    assert "no win probability" in locked.cards[0].body
    assert "locks aren't visible" not in locked.cards[0].body


def test_projections_blend_with_what_he_actually_does() -> None:
    assert blended_mean(28.4, []) == 28.4  # no games yet: the projection alone
    eight_games = [10.875] * 8
    assert round(blended_mean(28.4, eight_games), 1) == 20.6  # (10 * 28.4 + 87) / 18


def test_the_adds_left_this_week_are_shown_where_the_league_limits_them() -> None:
    limited = sheet(date(2026, 11, 2), 0.74).model_copy(
        update={"adds": FactAdds(allowed=4, left=3)}
    )
    games = weekly_report(limited, [], user_id=uuid4(), generated_at=NOW).cards[1]
    assert games.id == "weekly-games"
    assert games.body == "26 of your 30 games fit a starting slot. 3 of 4 adds left this week."
    assert games.data["adds"] == {"allowed": 4, "left": 3}
    spent = limited.model_copy(update={"adds": FactAdds(allowed=1, left=0)})
    games = weekly_report(spent, [], user_id=uuid4(), generated_at=NOW).cards[1]
    assert games.body.endswith(" 0 of 1 add left this week.")
    # A league with no limit says nothing about adds.
    unlimited = weekly_report(sheet(date(2026, 11, 2), 0.74), [], user_id=uuid4(), generated_at=NOW)
    assert "adds" not in unlimited.cards[1].body
    assert "adds" not in unlimited.cards[1].data


def test_each_move_is_its_own_card_with_its_numbers_as_bullets() -> None:
    s = sheet(date(2026, 11, 2), 0.74)
    rec = make_recommendation(
        league_id=s.league_id, call_type=CallType.STREAM, confidence=0.71,
        detail={"add_name": "New Guy", "drop_name": "Old Guy", "gain": 12.34, "games_added": 1},
    )  # fmt: skip
    move = weekly_report(s, [("move", rec)], user_id=uuid4(), generated_at=NOW).cards[2]
    assert move.kind is CardKind.MOVE
    assert move.title == "Add New Guy, drop Old Guy"
    assert move.items == ("+12.3 expected points this week", "1 more game in a starting slot")
    assert move.recommendation_id == rec.id  # still one logged call per card


def totals() -> RunningTotals:
    """Me 44 then 112 banked; the rival 30 then 90; both projected on to Friday."""
    days = [date(2026, 11, d) for d in (1, 2, 3, 4)]

    def team(name: str, mine: bool, banked: tuple[float, float], ahead: float) -> TeamTotals:
        return TeamTotals(
            name=name, mine=mine,
            points=(
                TotalsPoint(day=days[0], actual=0.0),
                TotalsPoint(day=days[1], actual=banked[0]),
                TotalsPoint(day=days[2], actual=banked[1], projected=banked[1]),
                TotalsPoint(day=days[3], projected=banked[1] + ahead),
            ),
        )  # fmt: skip

    return RunningTotals(teams=(team("Me", True, (44.0, 112.0), 40.0),
                                team("Rival", False, (30.0, 90.0), 35.0)))  # fmt: skip


def test_the_chart_rides_on_the_matchup_card() -> None:
    charted = sheet(date(2026, 11, 4), 0.6).model_copy(update={"running_totals": totals()})
    report = weekly_report(charted, [], user_id=uuid4(), generated_at=NOW)
    matchup = report.cards[0]
    assert matchup.chart == totals()
    assert report.cards[1].chart is None  # only the matchup card has one
    # It is part of the saved report: it survives the round trip the database and the API make.
    assert type(report).model_validate_json(report.model_dump_json()) == report


def test_no_chart_where_the_totals_are_not_real() -> None:
    report = weekly_report(sheet(date(2026, 11, 2), 0.74), [], user_id=uuid4(), generated_at=NOW)
    assert all(card.chart is None for card in report.cards)


def check(mine: bool, ours: float, reported: float) -> FactTotalCheck:
    return FactTotalCheck(
        name="Me" if mine else "Rival", mine=mine, ours=ours, reported=reported, platform="ESPN"
    )


def test_totals_that_match_the_platform_say_nothing() -> None:
    agreeing = sheet(date(2026, 11, 4), 0.6).model_copy(
        update={"banked_checks": (check(True, 150.0, 150.0), check(False, 133.0, 133.3))}
    )
    report = weekly_report(agreeing, [], user_id=uuid4(), generated_at=NOW)
    assert [c.id for c in report.cards] == [
        "weekly-matchup",
        "weekly-games",
        "weekly-below-replacement",
    ]
    everything = report.model_dump_json().lower()
    assert "espn" not in everything  # not even a "matches ESPN" line


def test_a_total_that_differs_from_the_platform_is_its_own_card_with_both_numbers() -> None:
    differing = sheet(date(2026, 11, 4), 0.6).model_copy(
        update={"banked_checks": (check(True, 150.0, 162.5), check(False, 133.0, 133.0))}
    )
    report = weekly_report(differing, [], user_id=uuid4(), generated_at=NOW)
    matchup, mismatch, *_ = report.cards
    assert matchup.id == "weekly-matchup"
    assert mismatch.id == "weekly-mismatch"  # right after the matchup it is about
    assert mismatch.title == "Our points so far differ from ESPN's"
    assert mismatch.items == ("Week 3 so far (you): ours 150.0, ESPN 162.5",)  # only the one off
    assert "1 of the 2 totals" in mismatch.body


def test_the_local_page_shows_the_charts_numbers_as_a_table() -> None:
    from fantasy_helper.reports.html import render

    charted = sheet(date(2026, 11, 4), 0.6).model_copy(update={"running_totals": totals()})
    report = weekly_report(charted, [], user_id=uuid4(), generated_at=NOW)
    page = render([report], title="Weekly", league_names={str(report.league_id): "League"})
    assert "<th>Me</th><th>Rival</th>" in page
    assert "<td>Mon Nov 2</td><td>44.0</td><td>30.0</td>" in page
    assert "<td>Wed Nov 4</td><td>152.0 (projected)</td><td>125.0 (projected)</td>" in page
