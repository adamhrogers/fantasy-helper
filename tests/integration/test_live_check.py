"""One check for changes over every league (ADR 0074), on recorded answers: what is asked,
what is saved, and which rosters and news each league is updated with."""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.nba import injury_report
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.ports import SystemClock
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.reports import ReportDocument, ReportKind
from fantasy_helper.domain.screens import LeagueScreen, ScreenMode
from fantasy_helper.domain.users import User
from fantasy_helper.identity.crosswalk import Resolver
from fantasy_helper.pipeline import live_check
from fantasy_helper.pipeline.ingest import run_ingest
from fantasy_helper.pipeline.live_check import Asked, Checked, Due
from fantasy_helper.pipeline.live_update import LeagueHeldError, Now, Roster
from fantasy_helper.storage.raw_store import LocalRawStore
from fantasy_helper.storage.repositories import database, league_data, leagues
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import (
    InjuryObservationRow,
    PlayerRow,
    RosterEntryRow,
    TransactionRow,
)
from tests.contract.conftest import RECORDED
from tests.integration.test_ingest import (
    KEY,
    FixedClock,
    seed_snapshots,
    serve_fixtures,
    setup_owner,
)
from tests.unit.test_nba_report import HEADINGS, TITLE, pdf, player

pytestmark = pytest.mark.db

AT = datetime(2026, 11, 6, 20, 1, tzinfo=UTC)  # 3:01 PM Eastern
TODAY = date(2026, 11, 6)


@pytest.fixture(autouse=True)
def that_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """The store files an answer by when it came: that morning's, not the day the tests run."""
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)
    ticks = count()
    monkeypatch.setattr(
        SystemClock, "now", lambda _self: AT - timedelta(hours=1, seconds=-next(ticks))
    )


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


@dataclass
class World:
    session: Session
    store: LocalRawStore
    owner: User
    calls: list[tuple[League, Roster | None, Now, Callable[[], None]]] = field(default_factory=list)
    report: httpx.Response = field(
        default_factory=lambda: nba_report(("Nobody, Known", "Utah Jazz", "Out"))
    )
    statuses: httpx.Response = field(default_factory=lambda: httpx.Response(404))
    note: Callable[..., bool] = lambda *_a, **_k: True  # what stands in for `update_league`
    monkeypatch: pytest.MonkeyPatch = field(default_factory=pytest.MonkeyPatch)
    last_seen: dict[Platform, datetime | None] = field(default_factory=dict)
    override: dict[str, httpx.Response] = field(default_factory=dict)  # by a part of the address

    def answer(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for part, response in self.override.items():
            if part in url:
                return response
        if "ak-static.cms.nba.com" in url:
            return self.report
        if "leaguedefaults" in url:
            return self.statuses
        return serve_fixtures(request)

    def check(self, at: datetime = AT) -> tuple[Asked, Checked]:
        client = _http.make_client(transport=httpx.MockTransport(self.answer))
        due = self.due(at)
        asked = live_check.ask(client, self.store, due, at)
        self.calls.clear()
        return asked, live_check.apply(self.session, client, self.store, due, asked, at)

    def due(self, at: datetime = AT) -> Due:
        return live_check.leagues_due(self.session, self.owner, KEY, at)

    def rows(self, column: Any) -> int:
        return self.session.scalar(select(func.count(column))) or 0


@pytest.fixture
def world(session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """Three leagues as the morning's ingest leaves them, each with today's report. Updating a
    league is test_live_update's: here it only notes what it was given."""
    owner = setup_owner(session)
    world = World(session, seed_snapshots(tmp_path / "raw"), owner, monkeypatch=monkeypatch)
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))
    done = run_ingest(session, client, store=world.store, user=owner, key=KEY, clock=FixedClock())
    assert done.errors == []
    for league in leagues.list_for_user(session, owner.id):
        team = min(team for team, *_ in league_data.latest_rosters(session, league.id))
        leagues.upsert(session, league.model_copy(update={"my_team_external_id": team}))
        report(session, league, TODAY)

    def update_league(
        _session: Session, league: League, _user: User, _report: ReportDocument,
        roster: Roster | None, now: Now, *, load_adds: Callable[[], None],
        last_seen: datetime | None,
    ) -> bool:  # fmt: skip
        world.last_seen[league.platform] = last_seen
        world.calls.append((league, roster, now, load_adds))
        return True

    monkeypatch.setattr(live_check, "update_league", update_league)
    world.note = update_league
    monkeypatch.setattr(live_check, "can_update", lambda *_a: True)
    # The recorded answers hold 40 of ESPN's 500 players.
    monkeypatch.setattr("fantasy_helper.adapters.espn.public.MIN_PLAYERS", 1)
    return world


def report(session: Session, league: League, day: date) -> None:
    saved_reports.save(
        session,
        ReportDocument(
            user_id=league.user_id, league_id=league.id, kind=ReportKind.DAILY, for_date=day,
            cards=(), generated_at=AT - timedelta(hours=9),
            screen=LeagueScreen(mode=ScreenMode.POINTS, week=3, week_start=day, week_end=day),
        ),
    )  # fmt: skip


def nba_report(*rows: tuple[str, str, str]) -> httpx.Response:
    """(player as the report writes him, team, status), all playing today."""
    first, *rest = [player(name, status, before=((265, team),)) for name, team, status in rows]
    day = ((24, f"{TODAY:%m/%d/%Y}"),)
    return httpx.Response(200, content=pdf((TITLE, HEADINGS, (*day, *first), *rest)))


def someone(session: Session) -> tuple[UUID, str, str]:
    """A rostered player: his id, his name as the report writes it, and his team's full name."""
    teams = {code: name for name, code in injury_report.TEAMS.items()}
    row = session.scalars(
        select(PlayerRow)
        .join(RosterEntryRow, RosterEntryRow.player_id == PlayerRow.id)
        .where(PlayerRow.nba_team.in_(list(teams)))
        .order_by(PlayerRow.full_name)
    ).first()
    assert row is not None
    assert row.nba_team is not None
    first, last = row.full_name.split(" ", 1)
    return row.id, f"{last}, {first}", teams[row.nba_team]


def statuses(changed: Callable[[dict[str, Any]], None] = lambda _p: None) -> httpx.Response:
    data = json.loads((RECORDED / "espn_public/players_projections.json").read_text())
    changed(data["players"][0]["player"])
    return httpx.Response(200, json=data)


# ---------------------------------------------------------------------------- what's asked


def test_every_league_gets_its_rosters_now_and_the_nbas_news(world: World) -> None:
    player_id, name, team = someone(world.session)
    world.report = nba_report((name, team, "Out"), ("Nobody, Known", team, "Out"))
    world.statuses = statuses()
    asked, checked = world.check()
    assert (checked.problems, checked.updated, checked.held) == ([], 3, 0)
    assert checked.unmatched == 1  # said, not dropped quietly
    for league, roster, now, _ in world.calls:
        assert roster is not None
        # The recorded rosters are the ones the ingest stored: nothing moved.
        assert {(e.team_external_id, pid, e.slot) for e, pid in roster} == set(
            league_data.latest_rosters(world.session, league.id)
        )
        assert now.news.status(player_id) is InjuryStatus.OUT
    assert len(asked.rosters) == 3


def test_a_report_is_saved_only_when_it_says_something_new(world: World) -> None:
    def saved() -> int:
        return len(world.store.keys_on("nba", "injury_report", TODAY))

    _, name, team = someone(world.session)
    world.report = nba_report((name, team, "Questionable"))
    client = _http.make_client(transport=httpx.MockTransport(world.answer))
    due = world.due()
    for expected in (1, 1):
        live_check.ask(client, world.store, due, AT)
        assert saved() == expected
    # The next one can't be read: the last one still counts, and the check says so.
    world.report = httpx.Response(200, content=b"%PDF-broken")
    asked = live_check.ask(client, world.store, due, AT)
    assert [r.status for r in asked.heard.report or ()] == [InjuryStatus.DAY_TO_DAY]
    assert "the NBA's injury report couldn't be read" in asked.problems
    world.report = httpx.Response(404)
    asked = live_check.ask(client, world.store, due, AT)
    assert len(asked.heard.report or ()) == 1
    assert "the NBA's injury report: none from the last 45 minutes" in asked.problems


def test_no_league_is_touched_when_who_is_hurt_isnt_known(world: World) -> None:
    """No report could be read, and none was saved: that isn't "nobody is hurt"."""
    world.report, world.statuses = httpx.Response(200, content=b"%PDF-broken"), statuses()
    asked, checked = world.check()
    assert asked.heard.report is None
    assert (world.calls, checked.updated) == ([], 0)
    assert checked.problems == ["the NBA's injury report couldn't be read"]


def test_a_report_that_cant_be_saved_still_counts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    player_id, name, team = someone(world.session)
    world.report, world.statuses = nba_report((name, team, "Out")), statuses()

    def full(**_: object) -> None:
        raise OSError("no space")

    monkeypatch.setattr(world.store, "put", full)
    asked = world.check()[0]
    assert "the NBA's injury report couldn't be saved" in asked.problems
    assert world.calls[0][2].news.status(player_id) is InjuryStatus.OUT


def test_a_player_listed_only_for_tomorrow_plays_tonight(world: World) -> None:
    world.statuses = statuses()
    player_id, name, team = someone(world.session)
    first = player(name, "Out", before=((24, f"{TODAY + timedelta(days=1):%m/%d/%Y}"),
                                        (265, team)))  # fmt: skip
    world.report = httpx.Response(200, content=pdf((TITLE, HEADINGS, first)))
    code = injury_report.TEAMS[team]
    for playing_tonight in (False, True):
        world.monkeypatch.setattr(
            "fantasy_helper.pipeline.live_news.nba.games_between",
            lambda *_a, on=playing_tonight: [(None, AT, TODAY, code, "XXX")] if on else [],
        )
        world.check()
        news = world.calls[0][2].news
        assert news.chance(player_id, TODAY + timedelta(days=1)) == 0.0
        assert news.status(player_id) is (None if playing_tonight else InjuryStatus.OUT)


def test_the_next_check_knows_when_a_leagues_rosters_were_last_seen(world: World) -> None:
    world.report, world.statuses = nba_report(("Nobody, Known", "Utah Jazz", "Out")), statuses()
    world.override["/rosters"] = httpx.Response(200, json=[])  # Sleeper's can't be read
    checked = world.check()[1]
    assert set(world.last_seen.values()) == {None}
    live_check.remember_seen(world.store, checked, AT)
    world.check(AT + timedelta(minutes=15))
    assert world.last_seen == {Platform.ESPN: AT, Platform.SLEEPER: None}


def test_a_status_change_at_espn_is_recorded_once_and_its_answer_saved(world: World) -> None:
    before = world.rows(InjuryObservationRow.id)
    world.statuses = statuses()  # as the morning's
    assert world.check()[1].status_changes == 0
    assert world.store.keys("espn", "player_statuses") == []

    def hurt(p: dict[str, Any]) -> None:
        p["injuryStatus"] = "ACTIVE" if p.get("injuryStatus") == "OUT" else "OUT"

    world.statuses = statuses(hurt)
    assert world.check()[1].status_changes == 1
    assert world.check()[1].status_changes == 0
    assert world.rows(InjuryObservationRow.id) == before + 1
    assert len(world.store.keys("espn", "player_statuses")) == 1


def test_a_cut_short_answer_from_espn_changes_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("fantasy_helper.adapters.espn.public.MIN_PLAYERS", 300)
    world.statuses = statuses(lambda p: p.update(injuryStatus="OUT"))
    before = world.rows(InjuryObservationRow.id)
    _, checked = world.check()
    assert "ESPN's statuses: far fewer players than usual" in checked.problems
    assert world.rows(InjuryObservationRow.id) == before
    assert checked.updated == 3  # the leagues are still looked at


# ------------------------------------------------------------------------- when it goes wrong


def test_a_league_whose_rosters_cant_be_read_keeps_the_stored_ones(world: World) -> None:
    world.report, world.statuses = nba_report(("Nobody, Known", "Utah Jazz", "Out")), statuses()
    world.override["/rosters"] = httpx.Response(200, json=[])  # an empty league is no league
    _, checked = world.check()
    rosters = {league.platform: roster for league, roster, *_ in world.calls}
    assert rosters[Platform.SLEEPER] is None
    assert rosters[Platform.ESPN] is not None
    assert len(checked.problems) == 1
    assert checked.problems[0].startswith("Sleeper rosters: ")


def test_a_player_nobody_knows_in_my_matchup_keeps_the_stored_rosters(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolve = Resolver.resolve
    mine = {
        league.id: league.my_team_external_id
        for league in leagues.list_for_user(world.session, world.owner.id)
    }
    asked, _ = world.check()
    sleeper = next(league for league in world.due().leagues if league.platform is Platform.SLEEPER)
    entries = asked.rosters[sleeper.id][1]
    mine_new = next(e.player for e in entries if e.team_external_id == mine[sleeper.id])
    monkeypatch.setattr(
        Resolver, "resolve",
        lambda self, key: None if key == mine_new else resolve(self, key),
    )  # fmt: skip
    _, checked = world.check()
    rosters = {league.platform: roster for league, roster, *_ in world.calls}
    assert rosters[Platform.SLEEPER] is None
    assert "a new player in a Sleeper matchup" in checked.problems


def test_one_league_failing_leaves_the_others_updated(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ok = world.note

    def update(session: Session, league: League, *args: Any, **kwargs: Any) -> bool:
        if league.platform is Platform.SLEEPER:
            leagues.upsert(session, league.model_copy(update={"name": "Half done"}))
            raise RuntimeError("boom")
        return ok(session, league, *args, **kwargs)

    monkeypatch.setattr(live_check, "update_league", update)
    _, checked = world.check()
    assert checked.updated == 2
    assert any(p.startswith("Sleeper league: ") for p in checked.problems)
    names = {lg.name for lg in leagues.list_for_user(world.session, world.owner.id)}
    assert "Half done" not in names

    def held(*_a: Any, **_k: Any) -> bool:
        raise LeagueHeldError(())

    monkeypatch.setattr(live_check, "update_league", held)
    _, checked = world.check()
    assert (checked.updated, checked.held) == (0, 3)
    assert not any("league:" in p for p in checked.problems)  # held isn't a failure


# --------------------------------------------------------------------------------- the rest


def test_todays_adds_are_loaded_from_each_platform(world: World) -> None:
    world.session.query(TransactionRow).delete()
    world.check()
    loaded = []
    for *_, load_adds in world.calls:
        before = world.rows(TransactionRow.id)
        load_adds()
        loaded.append(world.rows(TransactionRow.id) - before)
    assert sum(loaded) > 0


def test_only_leagues_with_todays_report_are_checked(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert len(world.due().leagues) == 3
    assert world.due().espn is not None
    assert world.due(AT + timedelta(days=1)).leagues == ()
    monkeypatch.setattr(
        live_check, "can_update", lambda _s, league, *_a: league.platform is Platform.SLEEPER
    )
    due = world.due()
    assert [league.platform for league in due.leagues] == [Platform.SLEEPER]
    assert due.espn is None  # no ESPN league: its login is never read


def test_the_run_lock_isnt_waited_for(engine: Engine) -> None:
    with Session(engine) as first, first.begin(), Session(engine) as second, second.begin():
        assert database.try_lock_pipeline(first)
        assert not database.try_lock_pipeline(second)
