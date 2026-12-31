"""The whole of `fh ingest`, end to end, on the recorded fixtures and a real database."""

import json
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from fantasy_helper.adapters import _http
from fantasy_helper.adapters.espn import mapper as espn_mapper
from fantasy_helper.adapters.espn import public as espn_public
from fantasy_helper.domain.league import League, LeagueFormat, Platform
from fantasy_helper.domain.ports import Alert, AlertPriority
from fantasy_helper.domain.runs import FailureKind, RunKind
from fantasy_helper.domain.users import EspnCredentials, Role, User
from fantasy_helper.facts.weekly import BENCHED
from fantasy_helper.identity.crosswalk import Resolver
from fantasy_helper.observability.events import RunEvents
from fantasy_helper.pipeline.fixtures import NEWS_FIXTURE, NEWS_PLAYER
from fantasy_helper.pipeline.ingest import LeagueResult, phone_summary, run_ingest
from fantasy_helper.storage import crypto
from fantasy_helper.storage.raw_store import LocalRawStore
from fantasy_helper.storage.repositories import (
    credentials,
    league_data,
    leagues,
    nba,
    players,
    users,
)
from fantasy_helper.storage.tables import (
    InjuryObservationRow,
    LeagueSettingsVersionRow,
    NbaGameRow,
    PlayerGameStatRow,
    PlayerRow,
    ProjectionValueRow,
    RawLoadRow,
    RosterEntryRow,
    TransactionRow,
)
from tests.contract.conftest import RECORDED

pytestmark = pytest.mark.db

KEY = crypto.load_key(crypto.generate_key())
NOW = datetime(2026, 11, 6, 17, 0, tzinfo=UTC)
SNAPSHOT_AT = datetime(2026, 11, 6, 11, 30, tzinfo=UTC)
ESPN_LEAGUES = {"111": "espn_points", "222": "espn_categories"}
SLEEPER_LEAGUE = "333"
FREE_AGENT = "990001"


class RecordingNotifier:
    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    def send(self, alert: Alert) -> None:
        self.alerts.append(alert)


class FixedClock:
    def now(self) -> datetime:
        return NOW


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_http, "_sleep", lambda _seconds: None)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def seed_snapshots(root: Path) -> LocalRawStore:
    store = LocalRawStore(root)
    public = {
        ("espn", "players_projections"): ("espn_public/players_projections.json", ""),
        ("espn", "game_logs"): ("espn_public/game_logs.json", ""),
        ("espn", "pro_schedule"): ("espn_public/pro_schedule.json", ""),
        ("sleeper", "players"): ("sleeper_public/players.json", ""),
        ("sleeper", "state"): ("sleeper_public/state.json", ""),
        ("sleeper", "projections_week"): (
            "sleeper_public/projections_week.json",
            "https://api.sleeper.com/projections/nba/2026/3",
        ),
    }
    for (source, dataset), (path, url) in public.items():
        body = (RECORDED / path).read_bytes()
        if dataset == "players":  # the recorded subset is all rostered: add one free agent
            players = json.loads(body)
            players[FREE_AGENT] = {
                "player_id": FREE_AGENT, "full_name": "Test Free Agent", "team": "SAS",
                "position": "SG", "fantasy_positions": ["SG"], "active": True,
                "birth_date": "2004-01-02",
            }  # fmt: skip
            body = json.dumps(players).encode()
        store.put(
            source=source, dataset=dataset, fetched_at=SNAPSHOT_AT, body=body, meta={"url": url}
        )
    return store


ESPN_NAMES = {"111": "Points", "222": "Categories"}  # what each platform calls the league
SLEEPER_NAME = "Sleeper"


def _named(path: Path, name: str) -> httpx.Response:
    """A recorded league answer with this name in place of the redacted one."""
    data = json.loads(path.read_text())
    (data["settings"] if path.stem == "settings" else data)["name"] = name
    return httpx.Response(200, json=data)


def serve_fixtures(request: httpx.Request) -> httpx.Response:
    url, params = str(request.url), request.url.params
    if "lm-api-reads.fantasy.espn.com" in url:
        league = re.search(r"/leagues/(\d+)", url)
        assert league, url
        folder = ESPN_LEAGUES[league.group(1)]
        views = set(params.get_list("view"))
        if "mTransactions2" in views:
            by_period = json.loads((RECORDED / folder / "transactions.json").read_text())[
                "by_scoring_period"
            ]
            return httpx.Response(
                200, json=by_period.get(params["scoringPeriodId"], {"transactions": []})
            )
        if views == {"mRoster"}:  # one day's lineups (scoringPeriodId): the recorded day
            name = "lineups" if (RECORDED / folder / "lineups.json").exists() else "teams_rosters"
            return httpx.Response(200, content=(RECORDED / folder / f"{name}.json").read_bytes())
        datasets = {"mSettings": "settings", "mTeam": "teams_rosters", "mMatchupScore": "matchups"}
        dataset = next(datasets[v] for v in views if v in datasets)
        if dataset == "settings":
            return _named(RECORDED / folder / "settings.json", ESPN_NAMES[league.group(1)])
        return httpx.Response(200, content=(RECORDED / folder / f"{dataset}.json").read_bytes())
    if url.startswith(
        espn_public.NEWS
    ):  # one player's recorded feed; the others have only an old note
        if params["playerId"] == NEWS_PLAYER:
            return httpx.Response(200, content=(RECORDED / NEWS_FIXTURE).read_bytes())
        old = {"id": 1, "type": "Rotowire", "playerId": params["playerId"], "headline": "Old.",
               "published": "2020-01-01T00:00:00Z"}  # fmt: skip
        return httpx.Response(200, json={"feed": [old]})
    path = request.url.path
    for pattern, fixture in (
        (rf"/league/{SLEEPER_LEAGUE}$", "league"), (r"/users$", "users"), (r"/rosters$", "rosters"),
        (r"/matchups/(\d+)$", "matchups_{}"), (r"/transactions/(\d+)$", "transactions_{}"),
    ):  # fmt: skip
        match = re.search(pattern, path)
        if match:
            name = fixture.format(*match.groups())
            if name == "league":
                return _named(RECORDED / "sleeper_points" / "league.json", SLEEPER_NAME)
            return httpx.Response(
                200, content=(RECORDED / "sleeper_points" / f"{name}.json").read_bytes()
            )
    raise AssertionError(f"unexpected request: {url}")


def setup_owner(session: Session) -> User:
    owner = users.create(
        session,
        User(email=f"{uuid.uuid4().hex[:8]}@example.com", display_name="Adam",
             timezone="America/New_York", role=Role.OWNER),
    )  # fmt: skip
    credentials.save_espn(
        session, owner.id, EspnCredentials(espn_s2=SecretStr("s2"), swid=SecretStr("{X}")), KEY
    )
    for external_id, name in ESPN_NAMES.items():
        espn = League(
            user_id=owner.id,
            platform=Platform.ESPN,
            external_id=external_id,
            season=2027,
            name=name,
        )
        leagues.upsert(session, espn)
    sleeper = League(
        user_id=owner.id,
        platform=Platform.SLEEPER,
        external_id=SLEEPER_LEAGUE,
        season=2027,
        name=SLEEPER_NAME,
    )
    leagues.upsert(session, sleeper)
    return owner


def count(session: Session, column: Any) -> int:
    return int(session.scalar(select(func.count(column))) or 0)


def test_ingest_loads_everything_and_is_idempotent(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Small batches, so the recorded box scores span several INSERT statements: the live
    # backfill (6,935 rows) once exceeded Postgres's 65,535-parameter limit in one statement.
    monkeypatch.setattr(nba, "GAME_LOG_CHUNK", 7)
    owner = setup_owner(session)
    store = seed_snapshots(tmp_path / "raw")
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))

    phone = RecordingNotifier()
    events = RunEvents(RunKind.INGEST, phone, label="Ingest")
    report = run_ingest(
        session, client, store=store, user=owner, key=KEY, clock=FixedClock(), events=events
    )
    assert [a.title for a in phone.alerts] == [
        "Ingest: League data fetched", "Ingest: Public data loaded", "Ingest: Leagues stored",
    ]  # fmt: skip
    assert {a.priority for a in phone.alerts} == {AlertPriority.LOW}
    names = [lg.name for lg in leagues.list_for_user(session, owner.id)]
    assert names
    assert not any(name in a.message for a in phone.alerts for name in names)
    detail, problems = phone_summary(report, attempts=1)
    assert detail.startswith("Leagues: 3 of 3 loaded.")
    # ("Sleeper" is both this test league's name and a platform, so it's left out of the check.)
    private = [n for n in names if n != "Sleeper"]
    assert not any(name in detail + " ".join(problems) for name in private)

    assert report.errors == []
    by_name = {lg.league.name: lg for lg in report.leagues}
    assert set(by_name) == {"Points", "Categories", "Sleeper"}
    points, sleeper = by_name["Points"], by_name["Sleeper"]
    formats = league_data.latest_formats(session, [lg.league.id for lg in report.leagues])
    assert {name: formats[lg.league.id] for name, lg in by_name.items()} == {
        "Points": LeagueFormat.POINTS, "Categories": LeagueFormat.CATEGORIES,
        "Sleeper": LeagueFormat.LOCK_IN,
    }  # fmt: skip
    assert (points.roster_entries, points.matchups, points.transactions) == (155, 90, 118)
    assert points.trades_without_players == 4  # ESPN hides other teams' proposals
    assert points.new_settings
    assert points.settings_version == 1
    assert all(
        lg.unresolved_players == 0 for lg in report.leagues
    )  # every rostered player resolves
    assert sleeper.matchups == 15
    raw_players = json.loads((RECORDED / "sleeper_public/players.json").read_text())
    rostered = {str(p) for r in json.loads((RECORDED / "sleeper_points/rosters.json").read_text())
                for p in r.get("players") or []}  # fmt: skip
    expected_free = 1 + sum(
        1 for pid, p in raw_players.items() if p.get("active") and pid not in rostered
    )
    assert sleeper.free_agents == expected_free  # every active player not on a roster
    assert sleeper.rostered_sleeper > 100
    assert sleeper.rostered_sleeper_linked / sleeper.rostered_sleeper > 0.8
    assert report.games > 0
    assert report.projection_snapshots == 2
    assert report.projection_rows > 0
    assert report.injury_changes > 0
    # The recorded schedule keeps 6 of 30 teams, so only those teams' games have box scores.
    assert report.game_log_payloads == 1
    assert report.game_log_rows > 20
    assert report.game_logs_unresolved == 0
    assert report.game_logs_unknown_game > 0
    assert count(session, PlayerGameStatRow.player_id) == report.game_log_rows
    assert report.database_bytes > 0

    players = count(session, PlayerRow.id)
    rows = (
        count(session, RosterEntryRow.id), count(session, TransactionRow.id),
        count(session, ProjectionValueRow.id), count(session, InjuryObservationRow.id),
        count(session, LeagueSettingsVersionRow.id), count(session, NbaGameRow.id),
    )  # fmt: skip

    again = run_ingest(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
    assert again.errors == []
    assert again.crosswalk.created == 0
    assert not again.crosswalk.linked
    assert (again.projection_snapshots, again.projection_rows, again.injury_changes) == (0, 0, 0)
    assert (again.game_log_payloads, again.game_log_rows) == (0, 0)
    assert not any(lg.new_settings for lg in again.leagues)
    assert count(session, PlayerRow.id) == players
    assert (
        count(session, RosterEntryRow.id), count(session, TransactionRow.id),
        count(session, ProjectionValueRow.id), count(session, InjuryObservationRow.id),
        count(session, LeagueSettingsVersionRow.id), count(session, NbaGameRow.id),
    ) == rows  # fmt: skip


def test_an_unmatched_player_is_counted_by_team_and_by_the_days_he_started(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What holds a league's calls (ADR 0057). A benched one's points never counted."""
    folder = next(p.parent for p in RECORDED.glob("*/lineups.json"))
    entries = espn_mapper.map_lineup(json.loads((folder / "lineups.json").read_text()))
    starter = next(e for e in entries if e.slot not in BENCHED)
    benched = next(e for e in entries if e.slot in BENCHED)
    unknown = {starter.player, benched.player}
    resolve = Resolver.resolve
    monkeypatch.setattr(
        Resolver, "resolve", lambda self, key: None if key in unknown else resolve(self, key)
    )
    report = run_ingest(
        session, _http.make_client(transport=httpx.MockTransport(serve_fixtures)),
        store=seed_snapshots(tmp_path / "raw"), user=setup_owner(session), key=KEY,
        clock=FixedClock(),
    )  # fmt: skip
    found = [lg for lg in report.leagues if lg.unresolved_starts]
    assert found
    for league in found:
        assert {team for team, _ in league.unresolved_starts} == {starter.team_external_id}
        assert sum(league.unresolved_by_team.values()) == league.unresolved_players


def save_rosters(store: LocalRawStore, at: datetime, rosters: Any) -> None:
    store.put(
        source="sleeper", dataset=f"leagues/{SLEEPER_LEAGUE}/rosters", fetched_at=at,
        body=json.dumps(rosters).encode(), meta={},
    )  # fmt: skip


def test_a_sleeper_day_is_put_together_from_the_lineups_saved_at_each_tip_off(
    session: Session, tmp_path: Path
) -> None:
    owner = setup_owner(session)
    store = seed_snapshots(tmp_path / "raw")
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))

    def ingest() -> LeagueResult:
        report = run_ingest(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
        (sleeper,) = [lg for lg in report.leagues if lg.league.platform is Platform.SLEEPER]
        assert sleeper.failure is None
        return sleeper

    wednesday = date(2026, 11, 4)
    found = ingest()
    league_id = found.league.id
    # Nothing was saved that day: nothing is made up from this morning's roster.
    assert league_data.roster_on(session, league_id, wednesday) == []

    games = nba.games_between(session, 2027, wednesday, wednesday)
    tips = {team: tip for _, tip, _, home, away in games for team in (home, away)}
    first, last = min(tips.values()), max(tips.values())
    assert first < last
    today = league_data.roster_on(session, league_id, date(2026, 11, 6))
    slots = {pid: (team, slot) for team, pid, slot in today}
    ids = players.external_ids(session, list(slots), "sleeper")
    nba_team = {pid: t for pid, (_, t) in players.names_and_teams(session, list(slots)).items()}
    played_in = nba.games_of(session, wednesday, list(slots))
    tip_of = {game: tip for game, tip, _, _, _ in games}

    def tip(pid: uuid.UUID) -> datetime | None:
        return tip_of.get(played_in[pid]) if pid in played_in else tips.get(nba_team[pid] or "")

    starters = [p for p, (_, slot) in slots.items() if slot not in ("BENCH", "IR")]
    early = next(p for p in starters if tip(p) == first)
    late = next(p for p in starters if tip(p) == last)
    idle = next(p for p in starters if tip(p) is None)

    now = json.loads((RECORDED / "sleeper_points" / "rosters.json").read_text())

    def without(*gone: uuid.UUID) -> Any:
        """The recorded rosters with these starters benched."""
        rosters = json.loads(json.dumps(now))
        for roster in rosters:
            roster["starters"] = [
                "0" if s in {ids[p] for p in gone} else s for s in roster["starters"]
            ]
        return rosters

    minute = timedelta(minutes=1)
    save_rosters(store, first - 14 * minute, without(early, late))
    save_rosters(store, first + minute, without(late))  # started him a moment before his game
    save_rosters(store, last - 14 * minute, without(early, late))  # benched again after it
    save_rosters(store, last + minute, without(early))
    save_rosters(store, last + 16 * minute, without(early, late, idle))
    ingest()
    lineup = {pid: slot for _, pid, slot in league_data.roster_on(session, league_id, wednesday)}
    assert set(lineup) == set(slots)
    assert lineup[early] == slots[early][1]
    assert lineup[late] == slots[late][1]
    assert lineup[idle] == slots[idle][1]  # no game: the last save used, not the last there is
    # Today's own roster is still the one read this morning.
    assert league_data.roster_on(session, league_id, date(2026, 11, 6)) == today

    # The league had one starting slot fewer that day: the slots are read from that day's answer.
    settings = json.loads((RECORDED / "sleeper_points" / "league.json").read_text())
    settings["roster_positions"].remove("C")
    store.put(
        source="sleeper", dataset=f"leagues/{SLEEPER_LEAGUE}/league", fetched_at=first,
        body=json.dumps(settings).encode(), meta={},
    )  # fmt: skip
    ingest()
    on_day = league_data.roster_on(session, league_id, wednesday)
    assert "C" in {slot for _, slot in slots.values()}
    assert "C" not in {slot for _, _, slot in on_day}


@pytest.mark.parametrize("body", [{"error": "busy"}, []])
def test_a_save_that_cant_be_read_costs_the_day_and_not_the_league(
    session: Session, tmp_path: Path, body: Any
) -> None:
    owner = setup_owner(session)
    store = seed_snapshots(tmp_path / "raw")
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))
    save_rosters(store, datetime(2026, 11, 6, 3, 1, tzinfo=UTC), body)  # the 10 PM game's save
    report = run_ingest(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
    (found,) = [lg for lg in report.leagues if lg.league.platform is Platform.SLEEPER]
    assert found.failure is None
    assert found.roster_entries
    assert found.old_lineups == 1  # said on the phone, not passed over
    assert league_data.roster_on(session, found.league.id, date(2026, 11, 5)) == []


def test_a_sleeper_player_dropped_before_his_game_is_on_no_team_that_day(
    session: Session, tmp_path: Path
) -> None:
    owner = setup_owner(session)
    store = seed_snapshots(tmp_path / "raw")
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))
    rosters = json.loads((RECORDED / "sleeper_points" / "rosters.json").read_text())
    gone = rosters[0]["starters"][0]
    save_rosters(store, datetime(2026, 11, 5, 11, 17, tzinfo=UTC), rosters)  # that morning

    def ingest() -> tuple[LeagueResult, str]:
        report = run_ingest(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
        (sleeper,) = [lg for lg in report.leagues if lg.league.platform is Platform.SLEEPER]
        _, problems = phone_summary(report, attempts=1)
        assert bool(sleeper.old_lineups) == any("near the start" in w for w in report.warnings)
        return sleeper, " ".join(problems)

    # Only the morning's save: it stands in, and says so.
    found, problems = ingest()
    assert found.old_lineups == 1  # the one game that night
    assert "1 of last night's games have no Sleeper lineup saved near the start" in problems

    rosters[0]["starters"][0] = "0"
    rosters[0]["players"].remove(gone)
    for hour in range(17, 30):  # noon to midnight Eastern, on the hour
        at = datetime(2026, 11, 5, tzinfo=UTC) + timedelta(hours=hour)
        save_rosters(store, at, rosters)
    found, problems = ingest()
    assert found.old_lineups == 0
    assert "Sleeper lineup" not in problems
    dropped = players.resolve_external(session, "sleeper", [gone])[gone]

    def on(day: date) -> set[uuid.UUID]:
        return {pid for _, pid, _ in league_data.roster_on(session, found.league.id, day)}

    assert dropped not in on(date(2026, 11, 5))
    assert dropped in on(date(2026, 11, 6))
    assert len(on(date(2026, 11, 5))) == len(on(date(2026, 11, 6))) - 1


def test_a_projection_pull_with_no_rows_is_read_once(session: Session, tmp_path: Path) -> None:
    """A pull that holds nothing (a week not yet projected) is marked loaded, so ingest doesn't
    read it from the raw store again every run. Pulls loaded before the marks existed count as
    loaded when they have rows (ADR 0031)."""
    owner = setup_owner(session)
    store = seed_snapshots(tmp_path / "raw")
    store.put(
        source="sleeper", dataset="projections_week",
        fetched_at=SNAPSHOT_AT.replace(minute=45), body=b"[]",
        meta={"url": "https://api.sleeper.com/projections/nba/2026/4"},
    )  # fmt: skip
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))

    def ingest() -> tuple[int, int]:
        report = run_ingest(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
        assert report.errors == []
        return report.projection_snapshots, report.projection_rows

    snapshots, rows = ingest()
    assert snapshots == 3  # ESPN's season, Sleeper's week, and the empty week
    assert rows > 0
    assert ingest() == (0, 0)

    # Without the marks, the pulls with rows are still done; only the empty one is read again.
    session.execute(delete(RawLoadRow).where(RawLoadRow.dataset.like("%projections%")))
    assert ingest() == (1, 0)
    assert ingest() == (0, 0)


def test_last_seasons_schedule_keeps_its_season_after_the_summer(
    session: Session, tmp_path: Path
) -> None:
    """On August 1 the newest schedule file can still be last season's. A season take is up with
    that season's last game, so its games must not move to the next season (ADR 0013)."""

    class August:
        def now(self) -> datetime:
            return datetime(2027, 8, 1, 14, tzinfo=UTC)

    owner = setup_owner(session)
    store = seed_snapshots(tmp_path / "raw")
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))
    run_ingest(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
    last_tip = nba.season_last_tip(session, 2027)
    assert last_tip is not None
    run_ingest(session, client, store=store, user=owner, key=KEY, clock=August())
    assert nba.season_last_tip(session, 2027) == last_tip
    assert nba.season_last_tip(session, 2028) is None


def test_a_league_renamed_on_its_platform_is_renamed_here(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = setup_owner(session)
    store = seed_snapshots(tmp_path / "raw")
    monkeypatch.setitem(ESPN_NAMES, "111", " Renamed on ESPN ")
    monkeypatch.setitem(ESPN_NAMES, "222", "  ")  # no usable name: keep the one we have
    monkeypatch.setattr(f"{__name__}.SLEEPER_NAME", "Renamed on Sleeper")
    client = _http.make_client(transport=httpx.MockTransport(serve_fixtures))
    before = {lg.id: lg.external_id for lg in leagues.list_for_user(session, owner.id)}

    report = run_ingest(session, client, store=store, user=owner, key=KEY, clock=FixedClock())

    assert report.errors == []
    after = {lg.external_id: lg for lg in leagues.list_for_user(session, owner.id)}
    assert {ext: lg.name for ext, lg in after.items()} == {
        "111": "Renamed on ESPN", "222": "Categories", SLEEPER_LEAGUE: "Renamed on Sleeper",
    }  # fmt: skip
    assert {lg.id: lg.external_id for lg in after.values()} == before  # the same leagues


def test_one_league_failing_never_stops_the_others(session: Session, tmp_path: Path) -> None:
    owner = setup_owner(session)
    store = seed_snapshots(tmp_path / "raw")

    def categories_league_down(request: httpx.Request) -> httpx.Response:
        if "/leagues/222" in str(request.url):
            return httpx.Response(503)
        return serve_fixtures(request)

    client = _http.make_client(transport=httpx.MockTransport(categories_league_down))
    report = run_ingest(session, client, store=store, user=owner, key=KEY, clock=FixedClock())
    by_name = {lg.league.name: lg for lg in report.leagues}
    assert by_name["Categories"].failure is FailureKind.SERVER_ERROR  # retryable
    assert by_name["Points"].failure is None
    assert by_name["Sleeper"].failure is None
    assert by_name["Points"].roster_entries == 155
    detail, problems = phone_summary(report, attempts=3)
    assert detail.startswith("Leagues: 2 of 3 loaded.")
    assert problems[0] == "1 ESPN league failed: the source's servers erred, after 3 attempts"
