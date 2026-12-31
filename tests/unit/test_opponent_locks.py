"""The opponent's locks in a lock-in league (ADR 0037): how an untold starter is valued, the
matchup's win chance and untold count, and the cards that show them (no database)."""

import statistics
from dataclasses import replace
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest

from fantasy_helper.adapters.sleeper import mapper as sleeper
from fantasy_helper.domain.facts import FactMatchup, FactSheet, SheetKind
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.player import Position
from fantasy_helper.domain.reports import CardKind
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.lock_in import week_value
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.facts.lock_in import GameScore, LockInSheet, OpponentStarter, OpponentWeek
from fantasy_helper.facts.weekly import TeamWeek, WeekPlayer
from fantasy_helper.pipeline.weekly import _project, lock_in_value, week_forecast
from fantasy_helper.reports.daily import lock_in_cards, opponent_locks_card
from fantasy_helper.reports.weekly import weekly_report
from tests.contract.conftest import recorded

MON, TUE, WED, SAT = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 4), date(2026, 11, 7)
NOW = datetime(2026, 11, 6, 17, 0, tzinfo=UTC)
RULES = sleeper.map_rules(recorded("sleeper_points/league.json")).rules


def player(
    name: str,
    *upcoming: date,
    slot: str = "UTIL",
    played: tuple[float, ...] = (),
    locked: float | None = None,
) -> WeekPlayer:
    # The engine seeds its simulation from the id, so a random one fails a close check by luck.
    pid = uuid5(NAMESPACE_DNS, name)
    pos = (Position.PG,)
    games = tuple((d, GameDistribution(30.0, 9.0)) for d in upcoming)
    # As `load_weekly` gives it: his latest game stays lockable until his team's next game tips,
    # and with no later game (done for the week) it stays lockable too.
    lockable = played[-1] if played else None
    return WeekPlayer(
        pid, name, "BOS", pos, slot, PlayerWeek(pid, pos, games), None, lockable,
        locked_points=locked, played_points=played,
    )  # fmt: skip


def team(name: str, *players: WeekPlayer) -> TeamWeek:
    return TeamWeek(team_external_id=name, name=name, players=players)


def test_an_untapped_finished_starter_counts_his_last_game() -> None:
    """Mine: not tapped means not locked, so his last game counts, a known score. The
    opponent's: not tapped means not known, so the spread of his games is kept."""
    done = player("Done", played=(20.0, 40.0, 30.0))
    assert lock_in_value(done) == (30.0, 0.0)
    points, variance = lock_in_value(done, untold_spread=True)
    assert points == 30.0
    assert variance == pytest.approx(statistics.pvariance([20.0, 40.0, 30.0]))


def test_a_tapped_lock_is_known_and_no_games_is_nothing() -> None:
    locked = player("Locked", SAT, played=(20.0, 40.0), locked=40.0)
    assert lock_in_value(locked, untold_spread=True) == (40.0, 0.0)
    assert lock_in_value(player("Idle")) == (0.0, 0.0)


def test_a_starter_with_games_left_is_the_engines_estimate() -> None:
    open_player = player("Open", SAT, played=(20.0,))
    expected = week_value(
        [d for _, d in open_player.week.games],
        latest=open_player.lockable_points,
        seed=open_player.player_id.int % 2**31,
    )
    assert lock_in_value(open_player, untold_spread=True) == expected


def out(p: WeekPlayer) -> WeekPlayer:
    """The same player, expected to miss every game he has left."""
    games = tuple((d, replace(g, play_probability=0.0)) for d, g in p.week.games)
    return replace(p, week=replace(p.week, games=games))


def test_a_starter_out_for_the_rest_of_the_week_is_done_for_it() -> None:
    """The game he already played counts, not a 0 for the ones he misses, also once his next game
    has tipped and nothing can be locked any more."""
    played = out(player("Out", SAT, played=(20.0, 40.0, 30.0)))
    for p in (played, replace(played, lockable_points=None)):
        assert lock_in_value(p) == (30.0, 0.0)
        points, variance = lock_in_value(p, untold_spread=True)
        assert points == 30.0
        assert variance == pytest.approx(statistics.pvariance([20.0, 40.0, 30.0]))
    assert lock_in_value(out(player("Never played", SAT))) == (0.0, 0.0)


def test_a_small_chance_to_play_is_never_worth_less_than_none() -> None:
    """Monday's 55 can't be locked any more, but it still counts if he sits the rest."""
    p = replace(player("Out", SAT, played=(55.0,)), lockable_points=None)
    likely = GameDistribution(30.0, 9.0, 0.60)
    unsure = replace(p, week=replace(p.week, games=((SAT, likely),)))
    points, variance = lock_in_value(unsure)
    assert points == pytest.approx(0.60 * 30 + 0.40 * 55, abs=0.6)
    assert variance > 0
    benched, _ = lock_in_value(replace(unsure, slot="BENCH"))
    assert benched == pytest.approx(0.60 * 30, abs=0.6)  # that 55 was never his team's


def test_playing_again_can_cost_a_lock_in_player_points() -> None:
    """Monday's 54 counts if he sits, and can't be locked any more. He is still listed, and a
    range never starts below what is locked."""
    star = replace(player("Star", SAT, played=(54.0,)), lockable_points=None)
    star = replace(star, week=replace(star.week, games=((SAT, GameDistribution(37, 9, 0.45)),)))
    locked = player("Locked", played=(300.0,), locked=300.0)
    sheet = weekly(team("Us", star, locked), team("Them", player("O", SAT)))
    forecast = week_forecast(sheet)  # type: ignore[arg-type]
    (swing,) = forecast.swings
    assert swing.gain == pytest.approx(-17, abs=0.7)
    assert swing.gain < swing.counted < 0
    assert forecast.ranges is not None
    assert forecast.ranges[0].low >= 300.0


def test_an_out_players_game_on_the_bench_never_counts() -> None:
    starter = player("Starter", played=(20.0, 30.0))
    benched = out(player("Benched", SAT, slot="BENCH", played=(55.0,)))
    sheet = SimpleNamespace(rules=RULES)
    projection = _project(sheet, team("Us", starter, benched), True)  # type: ignore[arg-type]
    assert projection.points == pytest.approx(30.0)
    assert benched.player_id not in projection.started


def test_a_game_played_on_the_bench_never_counts() -> None:
    starter = player("Starter", played=(20.0, 30.0))
    benched = player("Benched", slot="BENCH", played=(55.0,))
    sheet = SimpleNamespace(rules=RULES)
    projection = _project(sheet, team("Them", starter, benched), True, opponent=True)  # type: ignore[arg-type]
    assert projection.points == pytest.approx(30.0)
    assert projection.variance == pytest.approx(statistics.pvariance([20.0, 30.0]))
    assert benched.player_id not in projection.started


def weekly(mine: TeamWeek, theirs: TeamWeek | None) -> SimpleNamespace:
    return SimpleNamespace(
        rules=RULES, mine=mine, opponent=theirs, from_day=WED, week_start=MON,
        my_banked=None, their_banked=None, widening=1.0,
    )  # fmt: skip


def test_the_lock_in_matchup_has_a_win_chance_and_counts_the_untold() -> None:
    mine = team("Me", player("Mine", SAT, played=(30.0,)), player("Locked", locked=35.0))
    theirs = team(
        "Them",
        player("Untold", played=(25.0, 45.0)),  # played, not tapped
        player("Tapped", played=(25.0, 45.0), locked=25.0),
        player("Not Yet", SAT),  # no game played: nothing to tap
        player("Benched", slot="BENCH", played=(60.0,)),  # not a starter
    )
    m = week_forecast(weekly(mine, theirs)).matchup  # type: ignore[arg-type]
    assert m is not None
    assert m.win_probability is not None
    assert m.my_banked is None  # nothing banked in lock-in
    assert m.their_banked is None
    assert (m.their_untold, m.their_starters) == (1, 3)
    assert m.their_sd > 0  # the untold starter's spread is kept


def test_no_opponent_no_forecast() -> None:
    assert week_forecast(weekly(team("Me", player("Mine", SAT)), None)).matchup is None  # type: ignore[arg-type]


def weekly_card_for(matchup: FactMatchup) -> tuple[str, tuple[str, ...]]:
    sheet = FactSheet(
        league_id=uuid4(), kind=SheetKind.WEEKLY, week=3, from_day=WED, as_of=NOW,
        settings_version=1, points_league=True, games=9, startable=8, days=(),
        my_players=(), matchup=matchup,
    )  # fmt: skip
    report = weekly_report(sheet, [], user_id=uuid4(), generated_at=NOW, lock_in=True)
    card = next(c for c in report.cards if c.id == "weekly-matchup")
    return card.title, card.items


MATCHUP = FactMatchup(
    opponent="Them", my_points=410.0, my_sd=30.0, their_points=380.0, their_sd=35.0,
    win_probability=0.62, their_untold=4, their_starters=10,
)  # fmt: skip


def test_the_weekly_card_says_how_many_starters_are_untold() -> None:
    title, items = weekly_card_for(MATCHUP)
    assert title == "Week 3 vs Them: 62% to win (4 of 10 starters untold)"
    assert any(i.startswith("4 of Them's 10 starters untold") for i in items)

    told = weekly_card_for(MATCHUP.model_copy(update={"their_untold": 0}))
    assert told[0] == "Week 3 vs Them: 62% to win"
    assert not any("untold" in i for i in told[1])


def game(day: int, points: float) -> GameScore:
    return GameScore(uuid4(), date(2026, 11, day), points, True)


def lock_in_sheet(opponent: OpponentWeek | None) -> LockInSheet:
    league = League(user_id=uuid4(), platform=Platform.SLEEPER, external_id="1", season=2027,
                    name="League", my_team_external_id="1")  # fmt: skip
    return LockInSheet(
        league=league, rules=RULES, settings_version=1, for_date=date(2026, 11, 6), week=3,
        week_start=MON, week_end=date(2026, 11, 8), projection_snapshot_ids=(uuid4(),),
        prior_cv=0.385, starters=(), opponent=opponent,
    )  # fmt: skip


def opponent(*starters: OpponentStarter) -> OpponentWeek:
    return OpponentWeek(team="2", name="Them", starters=starters)


def starter(name: str, *games: GameScore, locked: GameScore | None = None) -> OpponentStarter:
    return OpponentStarter(uuid4(), name, "UTIL", games, locked)


def test_no_card_without_an_opponent_or_a_game_played() -> None:
    assert opponent_locks_card(lock_in_sheet(None), MATCHUP) is None
    assert opponent_locks_card(lock_in_sheet(opponent(starter("Not Yet"))), MATCHUP) is None


def test_the_card_offers_a_tap_per_game_and_marks_the_tapped_one() -> None:
    mon, wed = game(2, 25.0), game(4, 45.0)
    tapped = starter("Tapped", mon, wed, locked=mon)
    untold = starter("Untold", game(3, 30.0))
    s = lock_in_sheet(opponent(tapped, untold, starter("Not Yet")))

    card = opponent_locks_card(s, None)
    assert card is not None
    assert card.kind is CardKind.OPPONENT_LOCKS
    assert card.title == "Week 3: which of Them's starters locked?"
    assert "tomorrow" not in card.body  # no chance shown, so nothing to say about its taps
    assert card.items == (
        "Tapped (UTIL): locked Mon at 25.0",
        "Untold (UTIL): Tue 30.0, not tapped",
    )
    assert card.data is not None
    assert (card.data["untold"], card.data["starters"]) == (1, 3)
    players: Any = card.data["players"]  # what the app reads to draw the taps
    assert [p["name"] for p in players] == ["Tapped", "Untold"]
    assert players[0]["locked_game_id"] == str(mon.game_id)
    assert players[1]["locked_game_id"] is None
    assert [g["game_id"] for g in players[0]["games"]] == [str(mon.game_id), str(wed.game_id)]


def test_the_card_gives_the_chance_with_the_untold_count() -> None:
    s = lock_in_sheet(opponent(starter("Untold", game(3, 30.0)), starter("Not Yet")))
    card = opponent_locks_card(s, MATCHUP)
    assert card is not None
    assert card.title == "Week 3 vs Them: 62% to win (1 of 2 starters untold)"
    assert "a tap now counts from tomorrow's" in card.body
    assert card.items[0] == "Projected: you 410 (± 30), Them 380 (± 35)"
    assert card.data is not None
    assert "matchup" in card.data


def test_the_opponent_card_comes_last() -> None:
    s = lock_in_sheet(opponent(starter("Untold", game(3, 30.0))))
    assert [c.id for c in lock_in_cards(s, [], MATCHUP)] == ["lock-in-none", "opponent-locks"]
    no_opponent = replace(s, opponent=None)
    assert [c.id for c in lock_in_cards(no_opponent, [], MATCHUP)] == ["lock-in-none"]
