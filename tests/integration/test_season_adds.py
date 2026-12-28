"""Rest of season adds in the daily run (ADR 0061), against Postgres, in every kind of league.

The world is test_daily_recap's, on Thursday 2026-11-05, with a breakout added: player I, on no
team, has three big games. B is my weakest player with three games. The season is three days old
here, so the tests let it start on day one, except the one about that rule.
"""

import dataclasses
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import Platform, ScoringRules
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.recommendations import Action, CallType, Recommendation
from fantasy_helper.domain.records import ProjectionRecord
from fantasy_helper.domain.reports import Card, CardKind
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.domain.stats import Stat
from fantasy_helper.engine.lock_in import decide
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.facts import season as season_facts
from fantasy_helper.facts.weekly import load_weekly
from fantasy_helper.pipeline import daily as daily_pipeline
from fantasy_helper.pipeline.daily import DailyResult, LeagueDaily, daily_summary
from fantasy_helper.pipeline.ingest import IngestReport
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.repositories import recommendations as recs
from fantasy_helper.storage.tables import (
    InjuryObservationRow,
    PlayerExternalIdRow,
    PlayerGameStatRow,
    PlayerRow,
    ProjectionSnapshotRow,
    ProjectionValueRow,
)
from tests.integration.test_daily_recap import (
    CATEGORY_RULES,
    MON,
    NOW,
    POINTS_RULES,
    TUE,
    World,
    build_world,
    key,
)
from tests.integration.test_daily_sheets import run_league
from tests.integration.test_weekly_chart import FRI, THU, add_thursday_and_friday

pytestmark = pytest.mark.db


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


@pytest.fixture(autouse=True)
def from_day_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(season_facts, "FIRST_DAYS", 0)


def game(world: World, session: Session, name: str, day: date, pts: float) -> None:
    session.add(PlayerGameStatRow(
        player_id=player(session, world, name), game_id=world.game_ids[min(max(day, MON), TUE)],
        season=2027, game_date=day, scoring_period=1, team="BOS", played=True,
        pts=pts, reb=10.0, ast=5.0, tov=1.0, fgm=pts * 0.5, fga=pts,
    ))  # fmt: skip


def player(session: Session, world: World, name: str):  # type: ignore[no-untyped-def]
    if name in world.players:
        return world.players[name]
    return session.scalars(select(PlayerRow.id).where(PlayerRow.full_name == name)).one()


def breakout_world(
    session: Session,
    scoring: ScoringRules = POINTS_RULES,
    platform: Platform = Platform.ESPN,
    lock_in: bool = False,
) -> World:
    world = build_world(session, scoring=scoring, platform=platform, lock_in=lock_in)
    add_thursday_and_friday(session, world)
    for day in (MON, TUE):
        game(world, session, "I", day, 35.0)
    game(world, session, "B", TUE, 4.0)
    for name in ("I", "Filler 1", "Filler 2", "Filler 3"):
        session.add(PlayerExternalIdRow(
            source=platform.value, external_id=f"x-{name}", match_method="primary",
            player_id=player(session, world, name),
        ))  # fmt: skip
    # Filler 1 has one game. Filler 2 is out. Filler 3 has three games, all long ago.
    session.add(InjuryObservationRow(
        player_id=player(session, world, "Filler 2"), provider="sleeper", status="out",
        observed_at=NOW - timedelta(hours=8), note="",
    ))  # fmt: skip
    session.execute(delete(PlayerGameStatRow).where(
        PlayerGameStatRow.player_id == player(session, world, "Filler 3")
    ))  # fmt: skip
    old = MON - timedelta(days=20)
    for i, game_id in enumerate(world.game_ids.values()):
        session.add(PlayerGameStatRow(
            player_id=player(session, world, "Filler 3"), game_id=game_id, season=2027,
            game_date=old + timedelta(days=i), scoring_period=1, team="BOS", played=True, pts=90.0,
        ))  # fmt: skip
    session.flush()
    espn_projections(session, world)
    return world


def espn_projections(session: Session, world: World) -> None:
    """ESPN's season projections: everyone is a 20 point player, except my star."""
    nba.load_projections(
        session, provider=Provider.ESPN, scope=ProjectionScope.SEASON, season=2027, period=None,
        pulled_at=NOW - timedelta(hours=1), raw_key="espn-season",
        rows=[
            (ProjectionRecord(player=key(name), games=70.0, per_game={Stat.POINTS: pts}),
             world.players[name])
            for name, pts in {"A": 40.0, "B": 20.0, "C": 20.0, "I": 20.0}.items()
        ],
    )  # fmt: skip


def logged(session: Session, world: World) -> list[Recommendation]:
    return [
        r for r in recs.for_league(session, world.league.id) if r.call_type is CallType.ADD_DROP
    ]


def season_cards(out: LeagueDaily) -> list[Card]:
    assert out.report is not None
    return [c for c in out.report.cards if c.kind is CardKind.SEASON_MOVE]


@pytest.mark.parametrize(
    ("scoring", "platform", "lock_in"),
    [
        (POINTS_RULES, Platform.ESPN, False),
        (POINTS_RULES, Platform.SLEEPER, True),
        (CATEGORY_RULES, Platform.ESPN, False),
    ],
    ids=["points", "lock-in", "categories"],
)
def test_every_kind_of_league_gets_the_breakout(
    session: Session, scoring: ScoringRules, platform: Platform, lock_in: bool
) -> None:
    world = breakout_world(session, scoring, platform, lock_in)
    out = run_league(session, world.league, NOW)
    assert (out.failure, out.season_failure, out.screen_failure) == (None, None, None)
    assert (out.season_calls, out.new_season_calls) == (1, 1)

    (rec,) = logged(session, world)
    assert [(m.action, m.player_id) for m in rec.claim.moves] == [
        (Action.ADD, world.players["I"]), (Action.DROP, world.players["B"]),
    ]  # fmt: skip
    assert rec.expected_value is not None
    assert rec.expected_value > 0
    assert rec.first_tip_utc > NOW
    assert rec.outcome_window.end > rec.first_tip_utc
    # The baseline sorts by season average, which here finds the same player.
    assert rec.baseline_call.moves == rec.claim.moves

    # The screen and the card say what was logged, and who wasn't compared.
    assert out.report is not None
    assert out.report.screen is not None
    view = out.report.screen.season
    assert view is not None
    assert (view.judged, view.hurt, view.few_games, view.idle) == (1, 1, 1, 1)
    assert view.unmatched == 37  # the other Fillers: they played, but the platform has no id
    (move,) = view.moves
    assert move.recommendation_id == rec.id
    assert (move.add.name, move.drop.name) == ("Player I", "Player B")
    (card,) = season_cards(out)
    assert card.recommendation_id == rec.id
    assert card.title == "Rest of season: add Player I, drop Player B"
    assert card.body == (
        "Compared 1 free agent who has played this season. Left out: 1 listed out, "
        f"1 with too few games, 1 who haven't played lately, {view.unmatched} we couldn't match "
        "to this league's site."
    )
    if scoring is CATEGORY_RULES:
        assert move.add_value is None
        assert "PTS" in move.helps
        assert card.reason is not None
        assert "hasn't been tested" in card.reason
    else:
        assert move.add_value is not None
        assert move.drop_value is not None
        assert move.gain == pytest.approx((move.add_value - move.drop_value) / 2, abs=0.11)
        assert move.add_last == (55.0, 55.0, 34.0)
        assert card.items[0] == f"About +{move.gain:.1f} points a game"


def test_a_rerun_the_same_morning_adds_nothing_and_the_next_morning_logs_again(
    session: Session,
) -> None:
    world = breakout_world(session)
    first = run_league(session, world.league, NOW)
    again = run_league(session, world.league, NOW + timedelta(minutes=30))
    assert (again.season_calls, again.new_season_calls) == (1, 0)
    assert season_cards(again)[0].recommendation_id == season_cards(first)[0].recommendation_id
    tomorrow = run_league(session, world.league, NOW + timedelta(days=1))
    assert tomorrow.new_season_calls == 1
    assert len(logged(session, world)) == 2


def test_nothing_is_judged_in_the_first_weeks(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(season_facts, "FIRST_DAYS", 21)
    world = breakout_world(session)
    out = run_league(session, world.league, NOW)
    assert (out.season_calls, out.season_failure) == (0, None)
    assert out.report is not None
    assert out.report.screen is not None
    assert out.report.screen.season is None


def test_nothing_is_logged_after_the_weeks_last_tip(session: Session) -> None:
    world = breakout_world(session)
    out = run_league(session, world.league, datetime(2026, 11, 8, 12, 0, tzinfo=UTC))
    assert (out.season_calls, out.season_failure) == (0, None)
    assert logged(session, world) == []


def test_a_failure_is_a_warning_and_the_report_still_ships(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise ValueError("bad facts")

    monkeypatch.setattr(daily_pipeline, "load_season", broken)
    world = breakout_world(session)
    out = run_league(session, world.league, NOW)
    assert out.failure is None
    assert out.season_failure is FailureKind.BUG
    assert out.report is not None
    assert out.report.screen is not None
    assert "The rest of season adds couldn't be worked out today." in out.report.screen.warnings
    problems = daily_summary(DailyResult(ingest=IngestReport(), leagues=[out]), attempts=1)[1]
    assert any("rest of season adds failed" in p for p in problems)


@pytest.mark.parametrize("snapshot_left", [False, True])
def test_without_espns_projections_nothing_is_guessed(
    session: Session, snapshot_left: bool
) -> None:
    """Whether the whole snapshot is missing or only its rows."""
    world = breakout_world(session)
    session.execute(
        delete(ProjectionValueRow).where(
            ProjectionValueRow.snapshot_id.in_(
                select(ProjectionSnapshotRow.id).where(ProjectionSnapshotRow.provider == "espn")
            )
        )
    )
    if not snapshot_left:
        session.execute(
            delete(ProjectionSnapshotRow).where(ProjectionSnapshotRow.provider == "espn")
        )
    out = run_league(session, world.league, NOW)
    assert out.season_calls == 0
    assert out.season_failure is not None
    assert logged(session, world) == []


def test_a_player_the_report_says_to_lock_is_never_the_drop(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = decide

    def always_lock(*args, **kwargs):  # type: ignore[no-untyped-def]
        decision = real(*args, **kwargs)
        return decision and dataclasses.replace(decision, action=Action.LOCK)

    world = breakout_world(session, platform=Platform.SLEEPER, lock_in=True)
    lineup_games(session, world)
    monkeypatch.setattr(daily_pipeline, "decide", always_lock)
    out = run_league(session, world.league, NOW)
    to_lock = {
        r.claim.moves[0].player_id
        for r in recs.for_league(session, world.league.id)
        if r.call_type is CallType.LOCK_OR_PASS
    }
    assert world.players["B"] in to_lock
    assert out.season_failure is None
    assert not to_lock & {r.claim.moves[1].player_id for r in logged(session, world)}


def lineup_games(session: Session, world: World) -> None:
    """Projections for my starters' games on Thursday and Friday, so each has a call to make."""
    nba.load_projections(
        session, provider=Provider.SLEEPER, scope=ProjectionScope.WEEK, season=2027, period="1",
        pulled_at=NOW - timedelta(minutes=30), raw_key="rest-of-week",
        rows=[
            (ProjectionRecord(player=key(name), games=1.0, game_date=day,
                              per_game={Stat.POINTS: 20.0}), world.players[name])
            for name in ("A", "B") for day in (THU, FRI)
        ],
    )  # fmt: skip


def test_a_starters_last_game_of_the_week_isnt_dropped_while_it_can_be_locked(
    session: Session,
) -> None:
    world = breakout_world(session, platform=Platform.SLEEPER, lock_in=True)
    box_scores = nba.box_scores(session, 2027)
    week = load_weekly(session, world.league, now=NOW, box_scores=box_scores)
    b = world.players["B"]

    def droppable(**changes: object) -> bool:
        mine = tuple(
            dataclasses.replace(p, **changes) if p.player_id == b else p  # type: ignore[arg-type]
            for p in week.mine.players
        )
        ws = dataclasses.replace(week, mine=dataclasses.replace(week.mine, players=mine))
        sheet = season_facts.load_season(session, ws, now=NOW, box_scores=box_scores)
        assert sheet is not None
        return b in sheet.droppable

    over = PlayerWeek(b, (), ())
    assert droppable(lockable_points=None, locked_points=None)
    assert not droppable(lockable_points=14.0, week=over)
    assert droppable(lockable_points=14.0, week=over, slot="BENCH")
    assert not droppable(locked_points=14.0)


def test_adds_already_logged_are_shown_when_the_locks_and_the_recap_break(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(daily_pipeline, "_lock_in_cards", broken)
    monkeypatch.setattr(daily_pipeline, "load_daily", broken)
    world = breakout_world(session, platform=Platform.SLEEPER, lock_in=True)
    out = run_league(session, world.league, NOW)
    assert out.failure is not None
    assert out.season_calls == 1
    assert len(season_cards(out)) == 1
