"""The main screen's own rules (ADR 0054): what a screen can hold, and the leans and usual ranges
the engine gives it. The daily run's screens are tested against Postgres in tests/integration."""

import math
from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from fantasy_helper.domain.league import CategoryRule
from fantasy_helper.domain.screens import (
    CategoryBar,
    DayGames,
    GamesLeft,
    LeagueScreen,
    LockAdvice,
    LockBoard,
    LockGame,
    LockStarter,
    Mark,
    MoveSource,
    PlayerNight,
    ScreenMode,
    ScreenMove,
    ScreenPlayer,
    Standing,
)
from fantasy_helper.domain.stats import Stat, StatLine
from fantasy_helper.engine.distributions import GameDistribution, normal_cdf
from fantasy_helper.engine.recap import (
    SURPRISE_Z,
    USUAL_SPREADS,
    CategoryBaseline,
    Performance,
    category_lean,
)
from fantasy_helper.reports.ai import AiWords, ai_report
from tests.unit.test_ai_report import pick, report

BLOCKS = CategoryBaseline(CategoryRule(name="BLK", stat=Stat.BLOCKS), mean=0.5, sd=1.0)
TURNOVERS = CategoryBaseline(
    CategoryRule(name="TO", stat=Stat.TURNOVERS, higher_is_better=False), mean=1.5, sd=1.0
)
SHOOTING = CategoryBaseline(
    CategoryRule(name="FG%", ratio_of=(Stat.FIELD_GOALS_MADE, Stat.FIELD_GOALS_ATTEMPTED)),
    mean=0.0, sd=2.0, ratio=0.45,
)  # fmt: skip


def games(stat: Stat, *values: float) -> list[StatLine]:
    return [{stat: v} for v in values]


def shots(*made_of: tuple[float, float]) -> list[StatLine]:
    return [{Stat.FIELD_GOALS_MADE: m, Stat.FIELD_GOALS_ATTEMPTED: a} for m, a in made_of]


# ------------------------------------------------------------------------- how a lead is shaded


def test_a_lead_is_measured_in_the_gap_two_equal_teams_would_have() -> None:
    mine, theirs = games(Stat.BLOCKS, 1, 0), games(Stat.BLOCKS, 0, 0)
    # 1 ahead, over 4 games with a spread of 1 each: 1 / sqrt(4) = half a bar.
    assert category_lean(BLOCKS, mine, theirs) == pytest.approx(0.5)
    assert category_lean(BLOCKS, theirs, mine) == pytest.approx(-0.5)
    assert category_lean(BLOCKS, games(Stat.BLOCKS, 9), games(Stat.BLOCKS, 0)) == 1.0  # full
    # The same lead later in the week, over more games, is less clear.
    zeros = [0.0] * 20
    late = category_lean(BLOCKS, games(Stat.BLOCKS, 1, *zeros), games(Stat.BLOCKS, 0, *zeros))
    assert 0 < late < 0.5


def test_fewer_turnovers_is_ahead() -> None:
    fewer, more = games(Stat.TURNOVERS, 1), games(Stat.TURNOVERS, 2)
    assert category_lean(TURNOVERS, fewer, more) > 0
    assert category_lean(TURNOVERS, more, fewer) < 0


def test_a_rates_lead_counts_for_more_with_more_attempts() -> None:
    few = category_lean(SHOOTING, shots((6, 10)), shots((5, 10)))
    # .6 to .5; one game of 10 attempts each side with a spread of 2 makes: sqrt(4/100 * 2) = .283
    assert few == pytest.approx(0.1 / math.sqrt(0.08))
    many = category_lean(SHOOTING, shots(*[(6, 10)] * 9), shots(*[(5, 10)] * 9))
    assert many > few


def test_a_lead_with_nothing_to_measure_it_by_is_half_a_bar_and_a_tie_is_none() -> None:
    no_spread = CategoryBaseline(BLOCKS.category, mean=0.0, sd=0.0)  # opening night
    assert category_lean(no_spread, games(Stat.BLOCKS, 2), games(Stat.BLOCKS, 1)) == 0.5
    assert category_lean(SHOOTING, shots((5, 10)), []) == 0.5  # they haven't taken a shot
    assert category_lean(BLOCKS, [], []) == 0
    assert category_lean(BLOCKS, games(Stat.BLOCKS, 2), games(Stat.BLOCKS, 1, 1)) == 0


@given(
    st.lists(st.integers(0, 9), max_size=8),
    st.lists(st.integers(0, 9), max_size=8),
    st.sampled_from([BLOCKS, TURNOVERS]),
)
def test_a_lean_points_to_whoever_is_winning_and_swapping_sides_flips_it(
    mine: list[int], theirs: list[int], baseline: CategoryBaseline
) -> None:
    stat = baseline.category.stat
    assert stat is not None
    a, b = games(stat, *mine), games(stat, *theirs)
    lean = category_lean(baseline, a, b)
    assert -1 <= lean <= 1
    assert category_lean(baseline, b, a) == pytest.approx(-lean)
    ahead = sum(mine) - sum(theirs)
    ahead = ahead if baseline.category.higher_is_better else -ahead
    assert (lean > 0, lean < 0) == (ahead > 0, ahead < 0)


# ------------------------------------------------------------------------- the usual range


def performance(expected: GameDistribution | None) -> Performance:
    return Performance(
        player_id=uuid4(), name="Ada", nba_team="BOS", played=True, value=30.0, line={},
        expected=expected,
    )  # fmt: skip


def test_the_usual_range_is_the_middle_half_of_his_games() -> None:
    usual = GameDistribution(25.0, 4.0)
    low, high = performance(usual).usual_range or (0.0, 0.0)
    assert (low, high) == pytest.approx((22.32, 27.68))
    inside = normal_cdf((high - 25.0) / 4.0) - normal_cdf((low - 25.0) / 4.0)
    assert inside == pytest.approx(0.5, abs=0.005)
    # A league-wide surprise is a bigger miss, so it is always marked above or below.
    assert USUAL_SPREADS <= SURPRISE_Z
    assert performance(None).usual_range is None
    assert performance(GameDistribution(0.0, 0.0, 0.0)).usual_range is None  # not expected to play
    assert performance(GameDistribution(25.0, 0.0)).usual_range is None


@pytest.mark.parametrize("expected", [None, GameDistribution(0.0, 0.0, 0.0)])
def test_a_player_who_played_without_being_expected_to_still_has_a_range(
    expected: GameDistribution | None,
) -> None:
    # Joel Embiid, 2026-12-28: listed out, played, and had a score with no bar beside it.
    p = replace(performance(expected), usual=GameDistribution(24.0, 5.0))
    assert p.usual_range == pytest.approx((20.65, 27.35))
    assert p.usual_z == pytest.approx(1.2)
    assert p.z is None  # he never becomes a surprise: nothing was expected of him
    assert replace(p, played=False).usual_range is None


# ------------------------------------------------------------------------- what can't be saved


def test_a_screen_that_contradicts_itself_is_refused() -> None:
    day, pid = date(2026, 12, 24), uuid4()
    with pytest.raises(ValidationError, match="days' sum"):
        GamesLeft(slots=10, days=(DayGames(day=day, mine=3),), mine=4)
    with pytest.raises(ValidationError, match="every day or on none"):
        GamesLeft(slots=10, days=(DayGames(day=day, mine=3, theirs=2),), mine=3)
    with pytest.raises(ValidationError, match="leans the way"):
        CategoryBar(name="PTS", mine=5, theirs=4, ratio=False, higher_is_better=True,
                    standing=Standing.WINNING, lean=-0.4)  # fmt: skip
    with pytest.raises(ValidationError, match="both ends"):
        PlayerNight(player_id=pid, name="Ada", value=30, expected=25, low=20)
    with pytest.raises(ValidationError, match="usual range"):
        PlayerNight(player_id=pid, name="Ada", value=30, mark=Mark.ABOVE)
    game = LockGame(game_id=uuid4(), day=day, points=41.5)
    with pytest.raises(ValidationError, match="one of his games"):
        LockStarter(player_id=pid, name="Ada", slot="G", games=(game,), locked_game_id=uuid4())


# ------------------------------------------------------------------------- Claude's words


def screen(**more: object) -> LeagueScreen:
    days = {"week_start": date(2026, 12, 21), "week_end": date(2026, 12, 27)}
    return LeagueScreen.model_validate({"mode": ScreenMode.POINTS, "week": 10} | days | more)


def engine_move(add: ScreenPlayer, drop: ScreenPlayer) -> ScreenMove:
    return ScreenMove(source=MoveSource.ENGINE, recommendation_id=uuid4(), add=add, drop=drop,
                      gain=5.0, games_added=1, ahead=0.7)  # fmt: skip


def test_claudes_words_are_saved_apart_and_moves_it_left_out_stay_the_engines() -> None:
    kept = pick(9.5, 8.0, "low")
    add, drop = (m.player_id for m in kept.call.claim.moves)
    same = engine_move(
        ScreenPlayer(player_id=add, name="Dee Imaginary"),
        ScreenPlayer(player_id=drop, name="Ben Placeholder"),
    )
    other = engine_move(
        ScreenPlayer(player_id=uuid4(), name="X"), ScreenPlayer(player_id=uuid4(), name="Y")
    )
    engine = report().model_copy(update={"screen": screen(moves=(same, other))})
    out = ai_report(engine, AiWords("Short.", picks=(kept,), recap="Quiet."), None).screen
    assert out is not None
    assert (out.summary, out.recap) == ("Short.", "Quiet.")
    first, second = out.moves
    assert first.source is MoveSource.CLAUDE
    assert first.recommendation_id == kept.call.id
    # The numbers and the confidence are the logged ones, as on the card.
    assert (first.gain, first.games_added, first.confidence) == (8.0, 2, "low")
    assert (first.why, first.against) == ("He plays often.", "He may sit.")
    assert second == other


def test_claudes_lock_words_go_on_that_players_advice_only() -> None:
    advice = LockAdvice(
        recommendation_id=uuid4(), lock=True, score=46, waiting=39.8, near_tie=False, ahead=0.79,
        decide_by=datetime(2026, 12, 26, 0, 30, tzinfo=UTC),
    )  # fmt: skip
    ada = LockStarter(player_id=uuid4(), name="Ada", slot="G", advice=advice)
    ben = LockStarter(player_id=uuid4(), name="Ben", slot="F", advice=advice)
    cy = LockStarter(player_id=uuid4(), name="Cy", slot="C")
    board = LockBoard(mine=(ada, ben, cy))
    engine = report().model_copy(update={"screen": screen(mode="lock_in", locks=board)})
    words = AiWords("S.", locks={ada.player_id: "Take it.", cy.player_id: "No call to add to."})
    out = ai_report(engine, words, None).screen
    assert out is not None
    assert out.locks is not None
    got = out.locks.mine
    assert got[0].advice == advice.model_copy(update={"claude": "Take it."})
    assert got[1:] == (ben, cy)


def test_a_report_without_a_screen_gets_its_words_all_the_same() -> None:
    out = ai_report(report(), AiWords("Short."), None)
    assert out.screen is None
    assert out.cards[0].id == "ai-summary"
