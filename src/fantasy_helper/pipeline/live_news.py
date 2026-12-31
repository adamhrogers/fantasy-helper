"""Who is hurt right now, read every 15 minutes (ADR 0073): the NBA's injury report first, and
ESPN's statuses behind it for everyone the report doesn't list.

Both are saved raw when they say something new, so what the app knew at any moment can be checked
later.
"""

import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from fantasy_helper.adapters._http import RawResponse
from fantasy_helper.adapters.espn import mapper as espn
from fantasy_helper.adapters.espn import public as espn_public
from fantasy_helper.adapters.nba import injury_report
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.projections import InjuryStatus, Provider
from fantasy_helper.domain.records import GameStatusRecord
from fantasy_helper.facts.availability import NO_NEWS, GameNews
from fantasy_helper.identity.crosswalk import Resolver
from fantasy_helper.identity.names import normalize_name
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.retry import classify_exception, classify_status
from fantasy_helper.storage.raw_store import RawStore, make_key
from fantasy_helper.storage.repositories import nba, players

log = get_logger(__name__)


@dataclass
class Heard:
    """One check's answers, before they're matched to players."""

    report: list[GameStatusRecord] | None = None  # None: unknown, which isn't "nobody is hurt"
    statuses: RawResponse | None = None  # ESPN's
    problems: list[str] = field(default_factory=list)


def listen(client: httpx.Client, store: RawStore, season: int, now: datetime) -> Heard:
    """Never raises: each source fails on its own."""
    heard = Heard()
    heard.report = _nba_report(client, store, now, heard.problems)
    try:
        answer = espn_public.player_statuses(client, season)
        if not answer.ok:
            heard.problems.append(
                f"ESPN's statuses: {classify_status(answer.status_code).describe}"
            )
        elif len(json.loads(answer.body)["players"]) < espn_public.MIN_PLAYERS:
            heard.problems.append("ESPN's statuses: far fewer players than usual")
        else:
            heard.statuses = answer
    except Exception as exc:
        kind = classify_exception(exc)
        log.error("espn_statuses_failed", kind=kind.value, error=type(exc).__name__)
        heard.problems.append(f"ESPN's statuses: {kind.describe}")
    return heard


def _nba_report(
    client: httpx.Client, store: RawStore, now: datetime, problems: list[str]
) -> list[GameStatusRecord] | None:
    """The newest report, or the last one saved when there's no new one to read: without it, every
    player it lists would seem to have changed status. None: neither could be read."""
    try:
        last = _last_report(store, now)
    except Exception as exc:
        log.error("last_nba_report_unread", error=type(exc).__name__)
        last = None
    try:
        response = injury_report.fetch(client, now)
        if response is None:
            problems.append("the NBA's injury report: none from the last 45 minutes")
            return last
        found = injury_report.read(response.body)
    except Exception as exc:
        log.error("nba_report_unread", error=str(exc) or type(exc).__name__)
        problems.append("the NBA's injury report couldn't be read")
        return last
    if last is None or set(found) != set(last):
        try:
            store.put(
                source=injury_report.SOURCE,
                dataset=injury_report.DATASET,
                fetched_at=response.fetched_at,
                body=response.body,
                meta={"url": response.url, "status_code": 200, "items": len(found)},
            )
        except Exception as exc:
            log.error("nba_report_not_saved", error=type(exc).__name__)
            problems.append("the NBA's injury report couldn't be saved")
    return found


def _last_report(store: RawStore, now: datetime) -> list[GameStatusRecord] | None:
    today = now.date()
    keys = [
        key
        for day in (today - timedelta(days=1), today)  # the store files by UTC day
        for key in store.keys_on(injury_report.SOURCE, injury_report.DATASET, day)
    ]
    return injury_report.read(store.get(keys[-1])) if keys else None


def save_statuses(session: Session, store: RawStore, answer: RawResponse) -> int:
    """Record ESPN's status changes exactly as the morning's ingest does, and the answer they came
    from when there are any."""
    resolver = Resolver(session)
    observed = [
        (record, player_id)
        for record in espn.map_injuries(json.loads(answer.body))
        if (player_id := resolver.resolve(record.player)) is not None
    ]
    changes = nba.record_injury_changes(
        session,
        provider=Provider.ESPN,
        observed_at=answer.fetched_at,
        raw_key=make_key(answer.source, answer.dataset, answer.fetched_at),
        observations=observed,
    )
    if changes:
        store.put(
            source=answer.source,
            dataset=answer.dataset,
            fetched_at=answer.fetched_at,
            body=answer.body,
            meta={
                "url": answer.url,
                "params": dict(answer.params),
                "headers": dict(answer.headers),
                "status_code": answer.status_code,
            },
        )
    return changes


def game_news(
    session: Session, report: Iterable[GameStatusRecord], season: int, now: datetime
) -> tuple[GameNews, int]:
    """The report's games from today on, by player, and how many of its players for those games
    match nobody by name and team (most are two-way players no league can roster)."""
    today = now.astimezone(NBA_TIMEZONE).date()
    ahead = [r for r in report if r.game_date >= today]
    if not ahead:
        return NO_NEWS, 0
    known: dict[tuple[str, str], list[UUID]] = defaultdict(list)
    for player_id, name, team in players.by_name_and_team(session):
        known[(normalize_name(name), team)].append(player_id)
    games: dict[UUID, dict[date, InjuryStatus]] = defaultdict(dict)
    unmatched = set()
    for r in ahead:
        found = known.get((normalize_name(r.name), r.nba_team), [])
        if not found:
            unmatched.add((r.name, r.nba_team))
        for player_id in found:  # a player saved twice, once a platform, is still one player
            games[player_id][r.game_date] = r.status
    playing = {
        team for _, _, _, *teams in nba.games_between(session, season, today, today)
        for team in teams
    }  # fmt: skip
    tomorrows = {(normalize_name(r.name), r.nba_team) for r in ahead if r.nba_team in playing}
    tomorrows -= {(normalize_name(r.name), r.nba_team) for r in ahead if r.game_date == today}
    later_only = frozenset(pid for name in tomorrows for pid in known.get(name, []))
    return GameNews(games, later_only), len(unmatched)
