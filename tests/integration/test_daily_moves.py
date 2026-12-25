"""The engine's moves in the daily report (M4 B1, ADR 0048), against Postgres.

The world is test_stream_calls' streaming world: a daily-lineup points league with 3 adds a week,
on the morning of Thursday 2026-11-05, where the engine plans two moves (add I, then Filler 1)
and B and C tie as drops. The daily run logs the moves under the weekly overview's keys, with
their lineups, and shows them as cards before the recap; the weekly run that follows finds the
rows and adds none, even when the database hands it the players in another order.
"""

import dataclasses
import re
from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import League
from fantasy_helper.domain.recommendations import CallType
from fantasy_helper.domain.reports import CardKind, ReportKind
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.facts.weekly import WeeklySheet, load_weekly
from fantasy_helper.pipeline import daily as daily_pipeline
from fantasy_helper.pipeline import weekly as weekly_pipeline
from fantasy_helper.pipeline.daily import DailyResult, LeagueDaily, daily_summary
from fantasy_helper.pipeline.ingest import IngestReport
from fantasy_helper.storage.repositories import recommendations as recs
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import RecommendationRow
from tests.integration.test_daily_recap import NOW
from tests.integration.test_daily_sheets import run_league, stream_count
from tests.integration.test_stream_calls import (
    lineups_of,
    player_id,
    projections,
    streaming_world,
)
from tests.integration.test_weekly_chart import overview

pytestmark = pytest.mark.db


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def stream_keys(session: Session) -> set[str]:
    return set(
        session.scalars(
            select(RecommendationRow.dedupe_key).where(
                RecommendationRow.call_type == CallType.STREAM.value
            )
        )
    )


def problems(out: LeagueDaily) -> list[str]:
    result = DailyResult(ingest=IngestReport(), leagues=[out])
    return daily_summary(result, attempts=1)[1]


def test_the_daily_run_logs_the_engines_plan_and_shows_it_before_the_recap(
    session: Session,
) -> None:
    world = streaming_world(session)
    out = run_league(session, world.league, NOW)
    assert out.failure is None
    assert out.moves_failure is None
    assert (out.moves, out.new_moves) == (2, 2)
    assert out.report is not None
    assert out.sheet is not None

    # The calls are the daily sheet's engine plan, in order, with the lineups for grading.
    plan = out.sheet.engine_plan
    assert [m.add for m in plan] == [world.players["I"], player_id(session, "Filler 1")]
    assert stream_keys(session) == {f"stream:1:{m.add}:{m.drop}" for m in plan}
    logged = {
        c.id: c for c in recs.for_league(session, world.league.id) if c.call_type is CallType.STREAM
    }
    for c in logged.values():
        assert set(lineups_of(c)) == {"no_move", "engine", "baseline"}
        assert c.detail["week"] == 1
        assert c.first_tip_utc > NOW

    # The move cards come first, each pointing at its logged row; the recap follows.
    kinds = [c.kind for c in out.report.cards]
    assert kinds[:2] == [CardKind.MOVE, CardKind.MOVE]
    assert CardKind.MOVE not in kinds[2:]
    first, second = out.report.cards[:2]
    assert [first.id, second.id] == ["daily-move-0", "daily-move-1"]
    assert first.title == f"Add {plan[0].add_name}, drop {plan[0].drop_name}"
    assert first.body == "Engine plan, move 1 of 2. 3 of 3 adds left this week."
    assert second.body == "Engine plan, move 2 of 2. Counts on the moves above being made first."
    assert first.items[0] == f"+{plan[0].gain:.1f} expected points this week"
    for card in (first, second):
        assert card.recommendation_id in logged
        assert "lineups" not in card.data  # saved for grading, not shown
    # As saved, and as the phone app gets it.
    (saved,) = saved_reports.for_user(session, world.league.user_id, ReportKind.DAILY)
    assert [c.recommendation_id for c in saved.cards[:2]] == [
        first.recommendation_id,
        second.recommendation_id,
    ]


def test_the_weekly_run_finds_the_daily_runs_moves_and_adds_none(session: Session) -> None:
    world = streaming_world(session)
    daily = run_league(session, world.league, NOW)
    assert daily.report is not None
    before = stream_keys(session)
    assert len(before) == 2

    weekly = overview(session, world.league)
    assert weekly.report is not None
    assert stream_keys(session) == before
    daily_ids = [c.recommendation_id for c in daily.report.cards if c.kind is CardKind.MOVE]
    weekly_ids = [c.recommendation_id for c in weekly.report.cards if c.kind is CardKind.MOVE]
    assert weekly_ids == daily_ids


def test_an_exact_tie_names_the_same_drop_whatever_order_the_players_load_in(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B and C tie as drops. The daily run sees the week as loaded; the weekly run then gets the
    players and free agents reversed, as another row order could hand them over. Both sort by
    player id before planning, so the weekly run logs nothing new (ADR 0048)."""
    world = streaming_world(session)
    run_league(session, world.league, NOW)
    before = stream_keys(session)

    def reversed_week(*args: object, **kwargs: object) -> WeeklySheet:
        ws = load_weekly(*args, **kwargs)  # type: ignore[arg-type]
        return dataclasses.replace(
            ws,
            mine=dataclasses.replace(ws.mine, players=ws.mine.players[::-1]),
            free_agents=ws.free_agents[::-1],
        )

    monkeypatch.setattr(weekly_pipeline, "load_weekly", reversed_week)
    weekly = overview(session, world.league)
    assert weekly.new_calls == 0  # no move is new, and the daily run logged the odds too
    assert stream_keys(session) == before


def test_a_rerun_logs_nothing_new_and_shows_the_first_calls(session: Session) -> None:
    world = streaming_world(session)
    first = run_league(session, world.league, NOW)
    assert first.report is not None
    # Newer projections change the plan's numbers; the logged calls never change.
    projections(session, world, {"Filler 1": 62.0, "Filler 2": 20.0},
                NOW - timedelta(minutes=30), "newer")  # fmt: skip
    rerun = run_league(session, world.league, NOW + timedelta(minutes=5))
    assert rerun.report is not None
    assert rerun.report.id == first.report.id
    assert rerun.new_moves == 0
    assert stream_count(session) == 2
    assert [c.model_dump() for c in rerun.report.cards[:2]] == [
        c.model_dump() for c in first.report.cards[:2]
    ]


def test_no_moves_once_the_weeks_last_game_has_tipped(session: Session) -> None:
    world = streaming_world(session)
    late = NOW + timedelta(days=2)  # Saturday: Friday's games were the week's last
    out = run_league(session, world.league, late)
    assert out.moves == 0
    assert out.moves_failure is None
    assert stream_count(session) == 0
    assert out.report is None or all(c.kind is not CardKind.MOVE for c in out.report.cards)


@pytest.mark.parametrize(
    ("error", "kind"),
    [(httpx.ConnectError("down"), FailureKind.NETWORK), (RuntimeError("boom"), FailureKind.BUG)],
)
def test_moves_that_cant_be_logged_are_a_warning_and_the_recap_still_ships(
    session: Session, monkeypatch: pytest.MonkeyPatch, error: Exception, kind: FailureKind
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(daily_pipeline, "log_call", broken)
    monkeypatch.setattr(weekly_pipeline, "log_call", broken)  # the chance to win
    world = streaming_world(session)
    out = run_league(session, world.league, NOW)
    assert out.failure is None
    assert out.moves_failure is kind
    assert out.moves == 0
    assert stream_count(session) == 0
    assert out.report is not None
    assert all(c.kind is not CardKind.MOVE for c in out.report.cards)
    assert out.recap_cards > 0
    assert out.sheet is not None  # the writer's sheet doesn't depend on the calls
    assert out.odds_failure is kind  # logged the same way, so it fails with them
    line, odds = problems(out)
    assert odds.startswith("the matchup forecast or its call failed for 1 ESPN league (the report")
    assert re.fullmatch(
        r"the engine's moves failed for 1 ESPN league \(the recap is unaffected\): .+", line
    ), line


def test_a_broken_recap_beside_moves_is_a_warning_and_the_moves_ship(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def recap_down(session: Session, league: League, **kwargs):  # type: ignore[no-untyped-def]
        raise httpx.ConnectError("down")

    monkeypatch.setattr(daily_pipeline, "load_daily", recap_down)
    world = streaming_world(session)
    out = run_league(session, world.league, NOW)
    assert out.failure is None
    assert out.recap_failure is FailureKind.NETWORK
    assert out.report is not None
    assert [c.kind for c in out.report.cards] == [CardKind.MOVE, CardKind.MOVE]
    (line,) = problems(out)
    assert line.startswith("recap cards failed for 1 ESPN league (the moves are saved): ")


def test_the_phone_hears_counts_only(session: Session) -> None:
    world = streaming_world(session)
    out = run_league(session, world.league, NOW)
    detail, _ = daily_summary(DailyResult(ingest=IngestReport(), leagues=[out]), attempts=1)
    assert "Moves: 2 engine moves in 1 league (2 newly logged)." in detail
    assert stream_count(session) == 2
