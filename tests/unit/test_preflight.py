"""The wording and the projection count of the checks before a league's calls (ADR 0057)."""

from datetime import date
from uuid import uuid4

import pytest

from fantasy_helper.domain.holds import Hold, held_line
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.facts.weekly import TeamWeek, WeekPlayer
from fantasy_helper.pipeline.preflight import held_problems, projection_gaps

DAY = date(2026, 11, 5)
OUT = GameDistribution(0.0, 0.0, 0.0)
PLAYS = GameDistribution(30.0, 5.0, 1.0)


def player(
    *games: GameDistribution, unprojected: tuple[date, ...] = (), slot: str = "UTIL"
) -> WeekPlayer:
    pid = uuid4()
    week = PlayerWeek(pid, (), tuple((DAY, g) for g in games))
    return WeekPlayer(pid, "A Player", "BOS", (), slot, week, no_projection_days=unprojected)


def test_only_players_with_a_game_and_no_projection_at_all_are_gaps() -> None:
    team = TeamWeek("1", "My Team", (
        player(PLAYS),
        player(OUT),  # ruled out: a provider said he sits, so he isn't a gap
        player(PLAYS, unprojected=(DAY,)),  # projected for one game of two
        player(unprojected=(DAY,)),  # the gap
        player(),  # no game left
        player(unprojected=(DAY,), slot="IR"),
    ))  # fmt: skip
    assert projection_gaps(team) == (4, 1)


def test_every_reason_reads_as_part_of_a_sentence() -> None:
    for hold in Hold:
        assert hold.why
        assert not hold.why.endswith(".")
    line = held_line((Hold.GAMES_MISSING, Hold.SCORING_UNKNOWN))
    assert line == (
        "Today's calls are on hold: this week's games aren't loaded; "
        "this league scores something the app can't count yet."
    )


def test_the_phone_hears_counts_and_kinds_but_no_names() -> None:
    def league(platform: Platform) -> League:
        return League(
            user_id=uuid4(), platform=platform, external_id="1", season=2027, name="Secret Name"
        )

    lines = held_problems([
        (league(Platform.ESPN), (Hold.PLAYERS_UNMATCHED,), None),
        (league(Platform.ESPN), (Hold.PLAYERS_UNMATCHED,), None),
        (league(Platform.SLEEPER), (Hold.GAMES_MISSING,), None),
        (league(Platform.SLEEPER), (), None),
        (league(Platform.SLEEPER), (Hold.CHECK_FAILED,), FailureKind.DATABASE),
    ], 3)  # fmt: skip
    assert lines == [
        "calls held for 2 ESPN leagues: a player in this matchup couldn't be matched to a known "
        "player",
        "calls held for 1 Sleeper league: the check of this league's data didn't finish "
        "(the database was unreachable, after 3 attempts)",
        "calls held for 1 Sleeper league: this week's games aren't loaded",
    ]
    assert not any("Secret" in line for line in lines)


@pytest.mark.parametrize("held", [(), (Hold.CHECK_FAILED,)])
def test_no_line_without_a_hold(held: tuple[Hold, ...]) -> None:
    league = League(user_id=uuid4(), platform=Platform.ESPN, external_id="1", season=2027, name="L")
    assert len(held_problems([(league, held, None)], 1)) == len(held)
