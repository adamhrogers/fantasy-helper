"""A streaming call saves the lineups it will be graded against, through the real weekly path.

The world is the hand-built one of test_daily_recap, on the morning of Thursday 2026-11-05 with
Thursday's and Friday's games still ahead (see test_weekly_chart). The league limits adds to 3 a
matchup. My team has A (37 a game, two games, one UTIL slot taken each day) and two players who
average under replacement (B and C, no games left this week; they tie as drops, so tests never
depend on which goes first). Every projection a test loads keeps the replacement level above them.
Free agent I (30.4 a game, both
days) is worth +60.7 over B. Filler 1 has one huge Thursday game: the simple baseline picks him,
and the engine's second move adds him too (dropping C), taking Thursday's slot from I.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import (
    AcquisitionLimits,
    LeagueRules,
    LineupMode,
    RosterSlot,
)
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.recommendations import CallType, Recommendation
from fantasy_helper.domain.records import ProjectionRecord, RulesRecord
from fantasy_helper.domain.reports import CardKind
from fantasy_helper.domain.stats import Stat
from fantasy_helper.facts.weekly import load_weekly
from fantasy_helper.pipeline.stream_calls import stream_calls
from fantasy_helper.pipeline.weekly import _league_week
from fantasy_helper.storage.repositories import league_data, nba, users
from fantasy_helper.storage.repositories import recommendations as recs
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import (
    PlayerExternalIdRow,
    PlayerGameStatRow,
    PlayerRow,
    RecommendationRow,
)
from tests.integration.test_daily_recap import NOW, POINTS_RULES, TUE, World, build_world, key
from tests.integration.test_weekly_chart import FRI, THU, add_thursday_and_friday, overview

pytestmark = pytest.mark.db


@pytest.fixture
def session(engine: Engine):  # type: ignore[no-untyped-def]
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def projections(
    session: Session, world: World, fillers: dict[str, float], at: datetime, raw_key: str
) -> None:
    """The week's projections for the rest of the week: A and I every day, fillers on Thursday."""
    ids = {
        p.full_name: p.id
        for p in session.scalars(select(PlayerRow).where(PlayerRow.full_name.in_(list(fillers))))
    }
    rows = [
        (ProjectionRecord(player=key(n), games=1.0, game_date=d, per_game={Stat.POINTS: pts}),
         world.players[n])
        for n, pts in (("A", 36.0), ("I", 30.0))
        for d in (THU, FRI)
    ] + [
        (ProjectionRecord(player=key(n), games=1.0, game_date=THU, per_game={Stat.POINTS: pts}),
         ids[n])
        for n, pts in fillers.items()
    ]  # fmt: skip
    nba.load_projections(
        session, provider=Provider.SLEEPER, scope=ProjectionScope.WEEK, season=2027, period="1",
        pulled_at=at, raw_key=raw_key, rows=rows,
    )  # fmt: skip


def streaming_world(session: Session) -> World:
    world = build_world(session)
    add_thursday_and_friday(session, world)
    # B and C have three games of history (so they can be dropped) and average 4 points.
    for name in ("B", "C"):
        session.add(PlayerGameStatRow(
            player_id=world.players[name], game_id=world.game_ids[TUE], season=2027,
            game_date=TUE, scoring_period=2, team="BOS", played=True, pts=4.0,
        ))  # fmt: skip
    # The free agents, known to the platform.
    for name in ("Filler 1", "Filler 2"):
        pid = session.scalars(select(PlayerRow.id).where(PlayerRow.full_name == name)).one()
        session.add(PlayerExternalIdRow(source="espn", external_id=f"x-{name}", player_id=pid,
                                        match_method="primary"))  # fmt: skip
    session.add(PlayerExternalIdRow(source="espn", external_id="x-I", player_id=world.players["I"],
                                    match_method="primary"))  # fmt: skip
    rules = LeagueRules(
        team_count=3, scoring=POINTS_RULES, lineup_mode=LineupMode.DAILY,
        roster_slots=(RosterSlot.named("UTIL", 2), RosterSlot.named("BENCH", 2)),
        acquisition_limits=AcquisitionLimits(per_matchup=3),
    )  # fmt: skip
    league_data.save_rules(session, world.league.id, RulesRecord(rules=rules), NOW)
    session.flush()
    projections(session, world, {"Filler 1": 60.0, "Filler 2": 20.0},
                NOW - timedelta(hours=1), "free-agents")  # fmt: skip
    return world


def stream_rows(session: Session, world: World) -> list[RecommendationRow]:
    return list(session.scalars(
        select(RecommendationRow).where(
            RecommendationRow.league_id == world.league.id,
            RecommendationRow.call_type == CallType.STREAM.value,
        )
    ))  # fmt: skip


def calls(session: Session, world: World) -> dict[str, Recommendation]:
    return {
        str(c.detail["add"]) + ":" + str(c.detail["drop"]): c
        for c in recs.for_league(session, world.league.id)
        if c.call_type is CallType.STREAM
    }


def lineups_of(call: Recommendation) -> dict[str, Any]:
    lineups = call.detail["lineups"]
    assert isinstance(lineups, dict)
    return lineups


def player_id(session: Session, name: str) -> UUID:
    return session.scalars(select(PlayerRow.id).where(PlayerRow.full_name == name)).one()


def test_stream_calls_save_the_lineups_they_will_be_graded_against(session: Session) -> None:
    world = streaming_world(session)
    built = overview(session, world.league)
    assert built.sheet is not None
    a, i = world.players["A"], world.players["I"]
    f1 = player_id(session, "Filler 1")
    first, second = built.sheet.moves
    # B and C tie as drops (neither has a game left), so which goes first is not asserted.
    b, c = first.drop, second.drop
    assert {b, c} == {world.players["B"], world.players["C"]}
    assert first.add == i
    assert second.add == f1  # builds on the first: I is on the roster now
    saved = calls(session, world)
    assert len(saved) == 2
    thu, fri = THU.isoformat(), FRI.isoformat()
    # Hand worked. Move 1: with no move the second UTIL slot is empty; I takes it both days. The
    # baseline adds Filler 1 (one game, Thursday) for B.
    one = lineups_of(saved[f"{i}:{b}"])
    assert one == {
        "no_move": {str(a): [thu, fri]},
        "engine": {str(a): [thu, fri], str(i): [thu, fri]},
        "baseline": {str(a): [thu, fri], str(f1): [thu]},
    }
    # Move 2 starts from I on the roster. Filler 1 takes Thursday's slot from I; the baseline
    # is the engine's own add, so the two lineups are the same.
    two = lineups_of(saved[f"{f1}:{c}"])
    assert two["no_move"] == {str(a): [thu, fri], str(i): [thu, fri]}
    assert two["engine"] == {str(a): [thu, fri], str(i): [fri], str(f1): [thu]}
    assert two["baseline"] == two["engine"]
    # The existing keys are untouched and the numbers are what they were.
    for call, move in zip((saved[f"{i}:{b}"], saved[f"{f1}:{c}"]), (first, second), strict=True):
        assert set(call.detail) == {
            "add",
            "add_name",
            "drop",
            "drop_name",
            "gain",
            "games_added",
            "week",
            "lineups",
        }
        assert call.detail["week"] == 1
        assert call.detail["gain"] == pytest.approx(move.gain, abs=0.05)
        assert call.expected_value == move.gain


def test_the_logged_moves_are_the_sheets_moves(session: Session) -> None:
    world = streaming_world(session)
    built = overview(session, world.league)
    assert built.sheet is not None
    keys = {f"stream:1:{m.add}:{m.drop}" for m in built.sheet.moves}
    rows = session.scalars(
        select(RecommendationRow).where(
            RecommendationRow.league_id == world.league.id,
            RecommendationRow.call_type == CallType.STREAM.value,
        )
    )
    assert {r.dedupe_key for r in rows} == keys
    assert len(built.sheet.moves) == 2


def test_the_cards_and_the_saved_report_leave_the_lineups_out(session: Session) -> None:
    world = streaming_world(session)
    built = overview(session, world.league)
    assert built.report is not None
    saved = calls(session, world)
    cards = [c for c in built.report.cards if c.kind is CardKind.MOVE]
    assert len(cards) == 2
    (stored,) = saved_reports.for_user(session, world.league.user_id, built.report.kind)
    stored_cards = [c for c in stored.cards if c.kind is CardKind.MOVE]
    assert len(stored_cards) == 2
    for card in (*cards, *stored_cards):
        call = saved[f"{card.data['add']}:{card.data['drop']}"]
        assert "lineups" in call.detail
        assert "lineups" not in card.data
        assert card.data == {k: v for k, v in call.detail.items() if k != "lineups"}
    assert "lineups" not in stored.model_dump_json()


def test_a_rerun_before_tip_off_keeps_the_first_call_and_its_lineups(session: Session) -> None:
    world = streaming_world(session)
    first = overview(session, world.league)
    assert first.sheet is not None
    move = first.sheet.moves[0]
    key_ = f"stream:1:{move.add}:{move.drop}"

    def stored() -> RecommendationRow:
        session.expire_all()
        return session.scalars(
            select(RecommendationRow).where(
                RecommendationRow.league_id == world.league.id,
                RecommendationRow.dedupe_key == key_,
            )
        ).one()

    before = stored()
    before_id, before_lineups = before.id, dict(before.detail["lineups"])
    assert before_lineups["baseline"] == {
        str(world.players["A"]): [THU.isoformat(), FRI.isoformat()],
        str(player_id(session, "Filler 1")): [THU.isoformat()],
    }
    count = session.scalar(select(func.count()).select_from(RecommendationRow))

    # Newer projections: Filler 2 now has the biggest single game, though one game is still worth
    # less than I's two, so the baseline picks Filler 2 and the baseline lineup changes. The
    # replacement level stays above B and C, so both can be dropped in both runs and the first
    # move is the same one whichever of them sorts first.
    projections(session, world, {"Filler 1": 40.0, "Filler 2": 55.0},
                NOW + timedelta(minutes=5), "free-agents-2")  # fmt: skip
    owner = users.get_by_id(session, world.league.user_id)
    assert owner is not None
    later = NOW + timedelta(minutes=30)  # still before the first tip
    second = _league_week(session, world.league, owner, later, nba.box_scores(session, 2027))
    assert second.sheet is not None
    assert (second.sheet.moves[0].add, second.sheet.moves[0].drop) == (move.add, move.drop)
    # The new run really would have saved different lineups under this same key.
    ws = load_weekly(session, world.league, now=later, box_scores=nba.box_scores(session, 2027))
    fresh = stream_calls(ws, second.sheet.moves, user=owner, now=later)
    (fresh_call,) = [rec for k, rec in fresh if k == key_]
    assert fresh_call.detail["lineups"] != before_lineups
    after = stored()
    assert after.id == before_id
    assert after.detail["lineups"] == before_lineups
    assert session.scalar(
        select(func.count()).select_from(RecommendationRow).where(
            RecommendationRow.league_id == world.league.id,
            RecommendationRow.dedupe_key == key_,
        )
    ) == 1  # fmt: skip
    # The second run could add calls for moves that are new, never a second row for this key.
    assert count is not None
    assert (session.scalar(select(func.count()).select_from(RecommendationRow)) or 0) >= count


def test_a_stream_call_saved_before_lineups_existed_still_renders() -> None:
    from fantasy_helper.reports.moves import move_card
    from tests.unit.test_domain import make_recommendation

    rec = make_recommendation(
        call_type=CallType.STREAM,
        detail={"add_name": "New Guy", "drop_name": "Old Guy", "gain": 12.3, "games_added": 1},
    )
    card = move_card(0, rec, prefix="weekly")
    assert card.kind is CardKind.MOVE
    assert card.data == dict(rec.detail)
