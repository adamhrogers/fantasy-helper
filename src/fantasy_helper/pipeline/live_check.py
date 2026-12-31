"""One check for changes since the morning, over every league (ADR 0074): ask the NBA, ESPN and each
league first, then work out the leagues where something changed (`live_update.py`).

The questions are asked before the database is locked, so a slow answer never holds up a run.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from fantasy_helper.adapters._http import RawResponse
from fantasy_helper.adapters.espn import league as espn_league
from fantasy_helper.adapters.espn import mapper as espn
from fantasy_helper.adapters.sleeper import league as sleeper_league
from fantasy_helper.adapters.sleeper import mapper as sleeper
from fantasy_helper.domain.calendar import NBA_TIMEZONE, sleeper_week_of
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.domain.records import RosterEntryRecord
from fantasy_helper.domain.reports import ReportDocument, ReportKind
from fantasy_helper.domain.users import EspnCredentials, User
from fantasy_helper.identity.crosswalk import Resolver
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.box_cache import SOURCE, season_box_scores
from fantasy_helper.pipeline.ingest import PLATFORM_NAMES, keep
from fantasy_helper.pipeline.live_news import Heard, game_news, listen, save_statuses
from fantasy_helper.pipeline.live_update import (
    LeagueHeldError,
    Now,
    Roster,
    can_update,
    update_league,
)
from fantasy_helper.pipeline.retry import classify_exception
from fantasy_helper.pipeline.tip_lineups import saves_on
from fantasy_helper.storage.raw_store import RawStore, fetched_at_from_key
from fantasy_helper.storage.repositories import (
    credentials,
    league_data,
    leagues,
    nba,
)
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import PlayerGameStatRow

log = get_logger(__name__)
SEEN = "rosters_seen"


@dataclass(frozen=True)
class Due:
    """The leagues to check, read before anything is asked."""

    user: User
    leagues: tuple[League, ...]
    espn: EspnCredentials | None


@dataclass
class Asked:
    heard: Heard
    rosters: dict[UUID, tuple[RawResponse, list[RosterEntryRecord]]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


@dataclass
class Checked:
    updated: int = 0
    held: int = 0
    unmatched: int = 0  # players on the NBA's report we don't know
    status_changes: int = 0
    problems: list[str] = field(default_factory=list)
    seen: set[UUID] = field(default_factory=set)  # leagues whose rosters are now stored


def leagues_due(session: Session, user: User, key: bytes, at: datetime) -> Due:
    """Leagues with today's report and a game still to start. None before the morning's run, or
    when it failed: there is nothing to update."""
    reports = _todays(session, user, at)
    due = tuple(
        league
        for league in leagues.list_for_user(session, user.id)
        if league.id in reports and can_update(session, league, reports[league.id], at)
    )
    needs_login = any(league.platform is Platform.ESPN for league in due)
    return Due(user, due, credentials.load_espn(session, user.id, key) if needs_login else None)


def ask(client: httpx.Client, store: RawStore, due: Due, at: datetime) -> Asked:
    """Never raises: a league whose rosters can't be read keeps the ones it has."""
    asked = Asked(listen(client, store, max(league.season for league in due.leagues), at))
    asked.problems += asked.heard.problems
    for league in due.leagues:
        try:
            asked.rosters[league.id] = _rosters(client, store, league, due.espn, at)
        except Exception as exc:
            kind = classify_exception(exc)
            log.error("live_rosters_failed", platform=league.platform.value, kind=kind.value)
            asked.problems.append(f"{PLATFORM_NAMES[league.platform]} rosters: {kind.describe}")
    return asked


def apply(
    session: Session, client: httpx.Client, store: RawStore, due: Due, asked: Asked, at: datetime
) -> Checked:
    """Record what's new and update each league it touches. One league failing never stops the
    others, and leaves its own numbers as they were."""
    checked = Checked(problems=list(asked.problems))
    if asked.heard.statuses is not None:
        checked.status_changes = save_statuses(session, store, asked.heard.statuses)
    if asked.heard.report is None:
        return checked  # without it, everyone it lists would seem to be cleared to play
    season = max(league.season for league in due.leagues)
    news, checked.unmatched = game_news(session, asked.heard.report, season, at)
    seen = _last_seen(store, at)
    seasons: dict[int, list[PlayerGameStatRow]] = {}

    def box_scores(season: int) -> Sequence[PlayerGameStatRow]:
        if season not in seasons:
            seasons[season] = season_box_scores(session, store, season, at)
        return seasons[season]

    now = Now(at, news, box_scores)
    resolver = Resolver(session)
    reports = _todays(session, due.user, at)
    for league in due.leagues:
        report = reports.get(league.id)
        if report is None or not can_update(session, league, report, at):
            continue  # a run replaced it while the questions were being asked
        platform = league.platform.value
        try:
            with session.begin_nested():
                roster = _resolved(session, store, league, asked, resolver, at, checked.problems)
                checked.updated += update_league(
                    session,
                    league,
                    due.user,
                    report,
                    roster,
                    now,
                    last_seen=seen.get(league.id),
                    load_adds=lambda league=league: _load_adds(  # type: ignore[misc]
                        session, client, store, league, due.espn, at
                    ),
                )
            if roster is not None:
                checked.seen.add(league.id)
        except LeagueHeldError as exc:
            log.warning("live_update_held", platform=platform, reason=str(exc))
            checked.held += 1
        except Exception as exc:
            kind = classify_exception(exc)
            log.exception("live_update_failed", platform=platform, kind=kind.value)
            checked.problems.append(f"{PLATFORM_NAMES[league.platform]} league: {kind.describe}")
    return checked


def remember_seen(store: RawStore, checked: Checked, at: datetime) -> None:
    """Which leagues' rosters this check had, for the next one: a move it finds in a game that had
    started by then came too late for that game. Never raises."""
    if not checked.seen:
        return
    body = json.dumps(sorted(str(league_id) for league_id in checked.seen)).encode()
    try:
        store.put(source=SOURCE, dataset=SEEN, fetched_at=at, body=body, meta={})
    except Exception as exc:
        log.warning("rosters_seen_not_saved", error=type(exc).__name__)


def _last_seen(store: RawStore, at: datetime) -> dict[UUID, datetime]:
    """When a check last had each league's rosters, over the last few checks."""
    try:
        keys = [
            key
            for day in (at.date() - timedelta(days=1), at.date())
            for key in store.keys_on(SOURCE, SEEN, day)
        ][-4:]
        return {
            UUID(league_id): fetched_at_from_key(key)
            for key in keys
            for league_id in json.loads(store.get(key))
        }
    except Exception as exc:  # then half an hour after a start decides
        log.warning("rosters_seen_unread", error=type(exc).__name__)
        return {}


def _todays(session: Session, user: User, at: datetime) -> dict[UUID, ReportDocument]:
    today = at.astimezone(NBA_TIMEZONE).date()
    found = saved_reports.for_user(session, user.id, ReportKind.DAILY, today)
    return {report.league_id: report for report in found}


def _rosters(
    client: httpx.Client,
    store: RawStore,
    league: League,
    login: EspnCredentials | None,
    at: datetime,
) -> tuple[RawResponse, list[RosterEntryRecord]]:
    if league.platform is Platform.SLEEPER:
        answer = sleeper_league.fetch_rosters(client, league.external_id, asked_at=at)
        # Its slots and team names, as this morning's ingest saved them.
        today = at.astimezone(NBA_TIMEZONE).date()
        settings, users = (
            json.loads(store.get(saves_on(store, league, today, name)[-1][1]))
            for name in ("league", "users")
        )
        _, entries = sleeper.map_rosters(settings, json.loads(answer.body), users)
    else:
        if login is None:
            raise espn_league.EspnAccessError("no ESPN cookies saved", 401)
        answer = espn_league.fetch_teams_rosters(client, league.season, league.external_id, login)
        _, entries = espn.map_rosters(json.loads(answer.body))
    if not entries:
        raise ValueError("no players on any roster")
    return answer, entries


def _resolved(
    session: Session,
    store: RawStore,
    league: League,
    asked: Asked,
    resolver: Resolver,
    at: datetime,
    problems: list[str],
) -> Roster | None:
    """The rosters as they are now, or None to keep the stored ones: when they couldn't be read, or
    a team in the matchup has a player we don't know, whom the numbers would silently miss."""
    if league.id not in asked.rosters:
        return None
    answer, entries = asked.rosters[league.id]
    roster, unknown = [], set()
    for entry in entries:
        player_id = resolver.resolve(entry.player)
        if player_id is None:
            unknown.add(entry.team_external_id)
        else:
            roster.append((entry, player_id))
    me = league.my_team_external_id or ""
    calendar = nba.matchup_calendar(session, league.season, league.platform)
    if unknown and calendar is not None:
        week = calendar.week_of(at.astimezone(NBA_TIMEZONE).date())
        if unknown & {me, league_data.opponent(session, league.id, week, me)}:
            problems.append(f"a new player in a {PLATFORM_NAMES[league.platform]} matchup")
            return None
    stored = set(league_data.latest_rosters(session, league.id))
    if league.platform is Platform.ESPN and stored != {
        (e.team_external_id, pid, e.slot) for e, pid in roster
    }:
        keep(store, league, answer)  # Sleeper's are saved at every check already (ADR 0072)
    return roster


def _load_adds(
    session: Session,
    client: httpx.Client,
    store: RawStore,
    league: League,
    login: EspnCredentials | None,
    at: datetime,
) -> None:
    """Today's transactions, so the adds left this week count the one just made."""
    today = at.astimezone(NBA_TIMEZONE).date()
    opening = nba.season_start(session, league.season)
    if opening is None:
        return
    if league.platform is Platform.SLEEPER:
        week = sleeper_week_of(opening, today)
        answer = sleeper_league.fetch_transactions(client, league.external_id, week)
        records = sleeper.map_transactions(keep(store, league, answer))
    elif login is not None:
        period = espn.scoring_period_of(today, opening)
        answer = espn_league.fetch_transactions(
            client, league.season, league.external_id, login, period
        )
        records, _ = espn.map_transactions([keep(store, league, answer)])
    else:
        return
    league_data.upsert_transactions(session, league.id, records)
