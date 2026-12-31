"""Recalculating a matchup on request (ADR 0064), against Postgres: the week the morning saves, the
taps and the missed games applied to it, and the route the app calls."""

import json
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.sleeper import mapper as sleeper
from fantasy_helper.api import app as api_app
from fantasy_helper.domain.league import Platform
from fantasy_helper.domain.player import Position
from fantasy_helper.domain.screens import LeagueScreen, LockBoard, LockGame, LockStarter, ScreenMode
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.facts.weekly import TeamWeek, WeeklySheet, WeekPlayer
from fantasy_helper.pipeline import daily as daily_pipeline
from fantasy_helper.pipeline.daily import LeagueDaily
from fantasy_helper.pipeline.weekly import week_forecast
from fantasy_helper.pipeline.what_if import (
    Recalculated,
    UnknownGameError,
    dump_week,
    load_week,
    recalculate,
)
from fantasy_helper.storage.repositories import game_locks
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import (
    GameLockRow,
    NbaGameRow,
    PlayerExternalIdRow,
    PlayerRow,
    ReportRow,
)
from tests.contract.conftest import recorded
from tests.integration.test_api import Person, make_client, people  # noqa: F401 (a fixture)
from tests.integration.test_daily_recap import (
    CATEGORY_RULES,
    MON,
    NOW,
    TUE,
    World,
    build_world,
    tap,
)
from tests.integration.test_daily_sheets import Recorded, run_league, weekly_sheet
from tests.integration.test_stream_calls import streaming_world
from tests.integration.test_weekly_chart import FRI, THU, add_thursday_and_friday

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def saved(session: Session, out: LeagueDaily) -> tuple[WeeklySheet, LeagueScreen]:
    """What a recalculation starts from, read back from the database."""
    assert out.report is not None
    found = saved_reports.saved_week(session, out.league.user_id, out.report.id)
    assert found is not None
    assert found.screen is not None
    week = load_week(found.week)
    assert week is not None
    return week, found.screen


def taps_of(session: Session, world: World) -> dict[UUID, list[UUID]]:
    taps: dict[UUID, list[UUID]] = {}
    since = datetime(2026, 11, 2, tzinfo=UTC)
    for lock in game_locks.for_league_since(session, world.league.id, since):
        taps.setdefault(lock.player_id, []).append(lock.game_id)
    return taps


# ------------------------------------------------------------------------- the saved week


def test_every_recorded_league_recalculates_to_the_mornings_own_numbers(
    session: Session, tmp_path: Path
) -> None:
    result = Recorded(session, tmp_path).run()
    checked = set()
    for lg in result.leagues:
        assert lg.report is not None
        screen = lg.report.screen
        assert screen is not None
        chance = None if screen.matchup is None else screen.matchup.win_probability
        assert screen.can_recalculate == (chance is not None)
        row = session.scalars(select(ReportRow).where(ReportRow.league_id == lg.league.id)).one()
        if not screen.can_recalculate:
            assert row.saved_week is None
            continue
        assert len(json.dumps(row.saved_week)) < 60_000  # one a league a day, kept all season
        week, read_back = saved(session, lg)
        same = recalculate(week, read_back.locks, {}, ())
        assert same.before.matchup == same.after.matchup == screen.matchup
        assert same.after.totals == screen.totals
        checked.add(screen.mode)
    assert ScreenMode.LOCK_IN in checked


def test_no_week_is_saved_without_a_chance_to_win(session: Session) -> None:
    world = build_world(session, scoring=CATEGORY_RULES)
    out = run_league(session, world.league, NOW)
    assert out.report is not None
    assert out.report.screen is not None
    assert not out.report.screen.can_recalculate
    row = session.get_one(ReportRow, out.report.id)
    assert row.saved_week is None


def test_a_week_that_cant_be_saved_costs_only_the_button(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(daily_pipeline, "dump_week", broken)
    out = run_league(session, streaming_world(session).league, NOW)
    assert out.failure is None
    assert out.report is not None
    assert out.report.screen is not None
    assert out.report.screen.matchup is not None
    assert not out.report.screen.can_recalculate


def test_claudes_words_keep_the_week_and_a_rerun_replaces_it(session: Session) -> None:
    out = run_league(session, streaming_world(session).league, NOW)
    assert out.report is not None
    saved_reports.save(session, out.report)  # how Claude's version of the report is saved
    assert saved(session, out)[1].can_recalculate
    saved_reports.save_week(session, out.report.id, None)
    found = saved_reports.saved_week(session, out.league.user_id, out.report.id)
    assert found is not None
    assert found.week is None


def test_a_week_this_code_cant_read_is_none() -> None:
    assert load_week(None) is None
    assert load_week({"week": "from another version"}) is None


# ------------------------------------------------------------------------- locks


def test_taps_give_what_the_next_run_would_work_out(session: Session) -> None:
    """Mine and the opponent's, tapped after the report: the same totals and chance as loading the
    whole week again with those locks."""
    world = build_world(session, platform=Platform.SLEEPER, lock_in=True)
    add_thursday_and_friday(session, world)
    out = run_league(session, world.league, NOW)
    week, screen = saved(session, out)
    tap(session, world, "A", TUE)
    tap(session, world, "D", MON)
    again = recalculate(week, screen.locks, taps_of(session, world), ())
    fresh = week_forecast(weekly_sheet(session, world.league, NOW)).matchup
    assert again.after.matchup == fresh
    assert again.before.matchup == screen.matchup
    assert again.after.matchup != again.before.matchup


def test_a_lock_undone_since_the_report_is_undone_in_the_chance(session: Session) -> None:
    world = build_world(session, platform=Platform.SLEEPER, lock_in=True)
    add_thursday_and_friday(session, world)
    tap(session, world, "A", TUE)
    out = run_league(session, world.league, NOW)
    week, screen = saved(session, out)
    a = world.players["A"]
    game_locks.unlock(session, world.league.user_id, world.league.id, a, world.game_ids[TUE])
    again = recalculate(week, screen.locks, taps_of(session, world), ())
    assert again.after.matchup == week_forecast(weekly_sheet(session, world.league, NOW)).matchup
    assert again.after.matchup != again.before.matchup


# ------------------------------------------------------------------------- missed games


def test_a_missed_game_takes_out_its_points_and_nothing_else(session: Session) -> None:
    world = build_world(session)
    add_thursday_and_friday(session, world)  # A and D are projected on both days
    out = run_league(session, world.league, NOW)
    week, screen = saved(session, out)
    a, d = world.players["A"], world.players["D"]

    def points(result: Recalculated) -> tuple[float, float, float]:
        m = result.after.matchup
        assert m is not None
        assert m.win_probability is not None
        return m.my_points, m.their_points, m.win_probability

    base = points(recalculate(week, screen.locks, {}, ()))
    (thursday,) = [g for p in week.mine.players if p.player_id == a
                   for day, g in p.week.games if day == THU]  # fmt: skip
    without = recalculate(week, screen.locks, {}, {(a, THU)})
    mine = points(without)
    assert mine[0] == pytest.approx(base[0] - thursday.expected, abs=0.11)
    assert mine[1] == base[1]
    assert mine[2] < base[2]
    assert without.after.totals is not None  # the graph follows
    assert without.after.totals.teams[0].points[-1].projected == pytest.approx(mine[0], abs=0.11)

    # The opponent's player works the same way, in my favor.
    theirs = points(recalculate(week, screen.locks, {}, {(d, THU), (d, FRI)}))
    assert theirs[0] == base[0]
    assert theirs[1] < base[1]
    assert theirs[2] > base[2]


def test_a_game_that_isnt_there_is_refused(session: Session) -> None:
    week, screen = saved(session, run_league(session, streaming_world(session).league, NOW))
    with pytest.raises(UnknownGameError):
        recalculate(week, screen.locks, {}, {(uuid4(), THU)})


def test_ruled_out_of_his_last_game_a_lock_in_player_keeps_one_he_played(
    people: tuple[Person, Person],  # noqa: F811
) -> None:
    """Mia's window to lock closed (she sat out a game), so with no game left her last one played
    counts, as it does once the week is over."""
    week, board, (mia, *_) = hand_built(people[0])
    players = tuple(
        replace(p, lockable_points=None) if p.player_id == mia else p for p in week.mine.players
    )
    result = recalculate(
        replace(week, mine=replace(week.mine, players=players)), board, {}, {(mia, SUN)}
    )
    assert result.after.matchup is not None
    assert result.after.matchup.my_points == pytest.approx(45 + 25, abs=1.0)


# ------------------------------------------------------------------------- the route

SAT = date(2026, 11, 14)
SUN = date(2026, 11, 15)


def hand_built(person: Person) -> tuple[WeeklySheet, LockBoard, list[UUID]]:
    """A lock-in week: Mia has a finished game she can still lock and one left, Ned one left; the
    opponent's Oz has one left."""
    rules = sleeper.map_rules(recorded("sleeper_points/league.json")).rules
    mia, ned, oz, game = (uuid4() for _ in range(4))

    def player(pid: UUID, name: str, mean: float, played: float | None = None) -> WeekPlayer:
        pos = (Position.PG,)
        games = ((SUN, GameDistribution(mean, 9.0)),)
        return WeekPlayer(
            pid, name, "BOS", pos, "UTIL", PlayerWeek(pid, pos, games), None, played,
            played_points=() if played is None else (played,),
            played_days=() if played is None else (SAT,),
        )  # fmt: skip

    week = WeeklySheet(
        league=person.league, rules=rules, settings_version=1, week=4,
        week_start=date(2026, 11, 9), week_end=SUN, calendar_week=4, from_day=SUN,
        as_of=datetime(2026, 11, 15, 11, tzinfo=UTC),
        mine=TeamWeek("1", "Mine", (player(mia, "Mia", 30.0, 45.0), player(ned, "Ned", 25.0))),
        opponent=TeamWeek("2", "Theirs", (player(oz, "Oz", 55.0),)),
        free_agents=(), adds_left=None, adds_allowed=None, projection_snapshot_ids=(),
        first_tip_utc=None,
    )  # fmt: skip
    board = LockBoard(
        mine=(
            LockStarter(
                player_id=mia, name="Mia", slot="UTIL", lockable_game_id=game,
                games=(LockGame(game_id=game, day=SAT, points=45.0),),
            ),
            LockStarter(player_id=ned, name="Ned", slot="UTIL"),
        ),
    )  # fmt: skip
    return week, board, [mia, ned, oz, game]


@pytest.fixture
def lock_week(engine: Engine, people: tuple[Person, Person]) -> Iterator[dict[str, Any]]:  # noqa: F811
    """Ana's report with a week behind it, committed for the API to read."""
    ana, _ = people
    week, board, (mia, ned, oz, game) = hand_built(ana)
    matchup = week_forecast(week).matchup
    screen = LeagueScreen(
        mode=ScreenMode.LOCK_IN, week=4, week_start=week.week_start, week_end=SUN,
        opponent="Theirs", matchup=matchup, locks=board, can_recalculate=True,
    )  # fmt: skip
    with Session(engine) as session, session.begin():
        row = session.scalars(select(ReportRow).where(ReportRow.league_id == ana.league.id)).one()
        row.screen = screen.model_dump(mode="json")
        row.saved_week = dump_week(week)
        report_id = row.id
        for pid, name in ((mia, "Mia"), (ned, "Ned"), (oz, "Oz")):
            session.add(PlayerRow(id=pid, full_name=name, nba_team="BOS", positions=["PG"]))
        session.add(
            NbaGameRow(id=game, season=2027, espn_game_id=game.hex, scoring_period=1,
                       tip_utc=datetime(2026, 11, 15, 1, tzinfo=UTC), home_team="BOS",
                       away_team="NYK")
        )  # fmt: skip
        session.flush()
        espn = str(uuid4().int % 10**9)
        session.add(PlayerExternalIdRow(source="espn", external_id=espn, player_id=ned,
                                        match_method="primary"))  # fmt: skip
    yield {"report": report_id, "mia": mia, "ned": ned, "oz": oz, "game": game, "espn": espn}
    with Session(engine) as session, session.begin():
        gone = [mia, ned, oz]
        session.execute(delete(GameLockRow).where(GameLockRow.player_id.in_(gone)))
        session.execute(delete(PlayerExternalIdRow).where(PlayerExternalIdRow.player_id.in_(gone)))
        session.execute(delete(PlayerRow).where(PlayerRow.id.in_(gone)))
        session.execute(delete(NbaGameRow).where(NbaGameRow.id == game))


def ask(client: TestClient, who: Person, report: UUID, *missed: UUID) -> Any:
    body = {
        "report_id": str(report),
        "missed": [{"player_id": str(pid), "day": SUN.isoformat()} for pid in missed],
    }
    return client.post("/v1/recalculate", headers=who.headers(), json=body)


def test_the_route_counts_saved_taps_and_missed_games(
    engine: Engine,
    people: tuple[Person, Person],  # noqa: F811
    lock_week: dict[str, Any],
) -> None:
    ana, _ = people
    with make_client(engine) as client:
        same = ask(client, ana, lock_week["report"])
        assert same.status_code == 200
        got = same.json()
        assert got["before"] == got["after"]
        assert got["totals"] is None  # a lock-in league has no graph
        assert [p["name"] for p in got["mine"]] == ["Mia", "Ned"]
        assert got["mine"][1]["espn_id"] == lock_week["espn"]
        assert got["mine"][1]["games"] == [{"day": "2026-11-15", "points": 25.0, "chance": 1.0}]
        assert [p["name"] for p in got["theirs"]] == ["Oz"]

        # Ned out: 25 fewer. He's still listed with his game, to put it back.
        out = ask(client, ana, lock_week["report"], lock_week["ned"]).json()
        assert out["before"] == got["before"]
        assert out["after"]["my_points"] == pytest.approx(got["after"]["my_points"] - 25, abs=1.0)
        assert out["after"]["win_probability"] < got["after"]["win_probability"]
        assert out["mine"] == got["mine"]

        # A tap saved by the server counts without being sent, and settles Mia's week.
        lock = {"league_id": str(ana.league.id), "player_id": str(lock_week["mia"]),
                "game_id": str(lock_week["game"])}  # fmt: skip
        with Session(engine) as session, session.begin():
            game_locks.lock(
                session, ana.user.id, ana.league, UUID(lock["player_id"]), UUID(lock["game_id"]),
                at=datetime(2026, 11, 15, 12, tzinfo=UTC),
            )  # fmt: skip
        locked = ask(client, ana, lock_week["report"]).json()
        assert locked["before"] == got["before"]
        assert locked["after"]["my_points"] < got["after"]["my_points"]  # 45 for sure, no better
        assert [p["name"] for p in locked["mine"]] == ["Ned"]


def test_the_route_refuses_what_it_should(
    engine: Engine,
    people: tuple[Person, Person],  # noqa: F811
    lock_week: dict[str, Any],
) -> None:
    ana, ben = people
    report = lock_week["report"]
    with make_client(engine) as client:
        assert client.post("/v1/recalculate", json={"report_id": str(report)}).status_code == 401
        assert ask(client, ben, report).status_code == 404  # Ana's report looks like none
        assert ask(client, ana, uuid4()).status_code == 404
        assert ask(client, ana, report, uuid4()).status_code == 422
        assert ask(client, ana, report, *[uuid4()] * 101).status_code == 422
        with Session(engine) as session, session.begin():
            saved_reports.save_week(session, report, None)
        assert ask(client, ana, report).status_code == 409


def test_nobody_can_ask_again_and_again(
    engine: Engine,
    people: tuple[Person, Person],  # noqa: F811
    lock_week: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ana, ben = people
    monkeypatch.setattr(api_app, "RECALCULATIONS", (2, 60.0))
    with make_client(engine) as client:
        codes = [ask(client, ana, lock_week["report"]).status_code for _ in range(3)]
        assert codes == [200, 200, 429]
        assert ask(client, ben, lock_week["report"]).status_code == 404  # each has their own limit


def test_a_recalculation_is_quick(people: tuple[Person, Person]) -> None:  # noqa: F811
    """Two full lock-in teams, the slowest kind: every starter's week is simulated. Four players a
    team may not play, and each of them is worked out both ways."""
    week, board, _ = hand_built(people[0])
    games = tuple((SUN + timedelta(days=i), GameDistribution(30.0, 9.0)) for i in range(4))

    def full(team: TeamWeek) -> TeamWeek:
        ids = [uuid4() for _ in range(14)]
        unsure = tuple((day, replace(game, play_probability=0.45)) for day, game in games)
        one = team.players[0]
        return replace(team, players=tuple(
            replace(one, player_id=pid, week=PlayerWeek(pid, one.positions, played))
            for pid, played in zip(ids, [unsure] * 4 + [games] * 10, strict=True)
        ))  # fmt: skip

    assert week.opponent is not None
    started = time.perf_counter()
    recalculate(replace(week, mine=full(week.mine), opponent=full(week.opponent)), board, {}, ())
    taken = time.perf_counter() - started

    assert taken < 5
