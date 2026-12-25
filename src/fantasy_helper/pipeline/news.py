"""Player news, fetched once a morning and saved (ADR 0058).

ESPN's player list, already in the morning snapshot, says when each player's newest note was
published. Only a player with a note newer than the ones saved is asked about: a rostered player
in one of the user's leagues, or anyone the engine could suggest adding. Rostered players go
first, so when time runs out it is a free agent's news that waits for the next run.

Answers are saved raw, a batch of players to a file, and the table is filled from those files, so
it can be rebuilt from them. Nothing here ever stops a run: what fails is counted and tried again
on the next one.
"""

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from fantasy_helper.adapters._http import RawResponse
from fantasy_helper.adapters.espn import mapper as espn
from fantasy_helper.adapters.espn import public as espn_public
from fantasy_helper.domain.calendar import (
    NBA_TIMEZONE,
    matchup_week_of,
    season_end_year,
)
from fantasy_helper.domain.league import League
from fantasy_helper.domain.player import IdSource
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.facts.projections import snapshots_as_of
from fantasy_helper.identity.crosswalk import Resolver
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.retry import classify_exception, classify_status
from fantasy_helper.storage.raw_store import RawStore, fetched_at_from_key
from fantasy_helper.storage.repositories import league_data, nba, news, players, raw_loads

log = get_logger(__name__)

NEWS = ("espn", "player_news")
PROVIDER = "rotowire"
BATCH = 40  # players to a raw file: about 8 MB before it is compressed
# The first run asks about every player, about 1.5 minutes at 0.15 seconds each. The report is due
# at 8, and what's left over is fetched the next morning.
BUDGET_SECONDS = 240.0
REQUEST_SECONDS = 10.0  # an answer takes 0.15, so one this late isn't coming
GIVE_UP_AFTER = 3  # failures in a row: ESPN isn't answering, so stop asking


@dataclass
class NewsBudget:
    """Time to spend asking ESPN. One is shared by every attempt at a run, so running the leagues
    again never buys the news more time."""

    seconds: float = BUDGET_SECONDS
    clock: Callable[[], float] = time.monotonic


@dataclass
class NewsResult:
    due: int = 0  # players with a note newer than the ones saved
    fetched: int = 0  # of those, how many answered
    failed: int = 0  # how many didn't, or answered in a shape we don't know
    written: int = 0  # notes added or corrected
    failure: FailureKind | None = None  # the last thing that went wrong

    @property
    def waiting(self) -> int:
        """Players not asked about: time ran out, or ESPN stopped answering."""
        return self.due - self.fetched - self.failed


def load_news(
    session: Session,
    client: httpx.Client,
    *,
    store: RawStore,
    user_leagues: Sequence[League],
    now: datetime,
    budget: NewsBudget | None = None,
) -> NewsResult:
    """Never raises, and never undoes what it saved before something broke."""
    result = NewsResult()
    budget = budget or NewsBudget()
    try:
        with session.begin_nested():  # a query that breaks must not spoil the run's transaction
            resolver = Resolver(session)
        _load_saved(session, store, resolver, result)
        with session.begin_nested():
            due = _due(session, store, user_leagues, now)
        result.due = len(due)
        for start in range(0, len(due), BATCH):
            answers, stop = _fetch(client, due[start : start + BATCH], result, budget)
            if answers:
                key = _keep(store, answers)
                _load(session, store, resolver, key, result)
            if stop:
                break
    except Exception as exc:
        result.failure = classify_exception(exc)
        log.error("news_failed", kind=result.failure.value, error=type(exc).__name__)
    log.info(
        "news_loaded",
        due=result.due,
        fetched=result.fetched,
        failed=result.failed,
        waiting=result.waiting,
        written=result.written,
    )
    return result


def _due(
    session: Session,
    store: RawStore,
    user_leagues: Sequence[League],
    now: datetime,
) -> list[str]:
    """ESPN IDs of the players to ask about: rostered players first, then the newest news."""
    snapshots = store.keys("espn", "players_projections")
    if not snapshots:
        return []
    newest = espn.map_news_dates(json.loads(store.get(snapshots[-1])))
    rostered = {
        pid
        for league in user_leagues
        for _, pid, _ in league_data.latest_rosters(session, league.id)
    }
    wanted = rostered | _projected(session, now)
    saved = news.latest_published(session, PROVIDER)
    season = season_end_year(now.astimezone(NBA_TIMEZONE).date())
    known = players.resolve_external(session, IdSource.ESPN.value, list(newest))
    due = [
        (pid not in rostered, -at.timestamp(), espn_id)
        for espn_id, at in newest.items()
        if (pid := known.get(espn_id)) in wanted
        and pid is not None
        and _season(at) == season
        and (pid not in saved or saved[pid] < at)
    ]
    return [espn_id for _, _, espn_id in sorted(due)]


def _projected(session: Session, now: datetime) -> set[UUID]:
    """Everyone the engine could suggest: it adds only players with a projection."""
    today = now.astimezone(NBA_TIMEZONE).date()
    opening = nba.season_start(session, season_end_year(today))
    if opening is None or today < opening:
        return set()
    snapshots = snapshots_as_of(session, matchup_week_of(opening, today), now)
    return nba.projected_players(session, [s for s in snapshots.values() if s])


def _fetch(
    client: httpx.Client,
    espn_ids: Sequence[str],
    result: NewsResult,
    budget: NewsBudget,
) -> tuple[list[tuple[str, RawResponse]], bool]:
    """(answers by ESPN ID, whether to stop asking)."""
    answers: list[tuple[str, RawResponse]] = []
    in_a_row = 0
    for espn_id in espn_ids:
        if budget.seconds <= 0:
            return answers, True
        started = budget.clock()
        kind: FailureKind | None = None
        try:
            response = espn_public.player_news(
                client, espn_id, timeout=min(REQUEST_SECONDS, budget.seconds)
            )
            if not response.ok:
                kind = classify_status(response.status_code)
            else:
                # Only an answer we can read is kept. He has a newer note, so a feed with none means
                # ESPN changed what it calls them (603 of 603 feeds had one on 2026-12-25).
                if not espn.map_news(json.loads(response.body)):
                    kind = FailureKind.FORMAT_CHANGED
        except Exception as exc:
            kind = classify_exception(exc)
        budget.seconds -= budget.clock() - started
        if kind is None:
            answers.append((espn_id, response))
            result.fetched += 1
            in_a_row = 0
            continue
        result.failed += 1
        result.failure = kind
        in_a_row += 1
        if in_a_row >= GIVE_UP_AFTER:
            return answers, True
    return answers, False


def _keep(store: RawStore, answers: list[tuple[str, RawResponse]]) -> str:
    """One raw file for the batch: each player's answer as it came, under his ESPN ID."""
    body = b",".join(json.dumps(espn_id).encode() + b":" + r.body for espn_id, r in answers)
    last = answers[-1][1]
    return store.put(
        source=NEWS[0],
        dataset=NEWS[1],
        fetched_at=last.fetched_at,
        body=b'{"players":{' + body + b"}}",
        meta={"url": last.url, "players": len(answers), "limit": espn_public.NEWS_LIMIT},
    )


def _load_saved(session: Session, store: RawStore, resolver: Resolver, result: NewsResult) -> None:
    """Every raw file not loaded yet: a run that broke after fetching, or an empty table."""
    with session.begin_nested():
        done = raw_loads.loaded_keys(session, "/".join(NEWS))
    for key in store.keys(*NEWS):
        if key in done:
            continue
        try:
            _load(session, store, resolver, key, result)
        except Exception as exc:  # one file must not keep today's news out
            result.failure = classify_exception(exc)
            log.error("news_file_not_loaded", key=key, kind=result.failure.value)


def _load(
    session: Session, store: RawStore, resolver: Resolver, key: str, result: NewsResult
) -> None:
    """One raw file into the table, all of it or none. Only notes from the season it was fetched
    in: a quiet player's feed goes back years."""
    seen_at = fetched_at_from_key(key)
    season = _season(seen_at)
    rows = []
    for answer in json.loads(store.get(key))["players"].values():
        for note in espn.map_news(answer):
            player_id = resolver.resolve(note.player)
            if player_id is not None and _season(note.published_at) == season:
                rows.append((note, player_id))
    with session.begin_nested():
        written = news.save(session, provider=PROVIDER, season=season, seen_at=seen_at, rows=rows)
        raw_loads.mark_loaded(session, key, dataset="/".join(NEWS), rows=written)
    result.written += written


def _season(at: datetime) -> int:
    return season_end_year(at.astimezone(NBA_TIMEZONE).date())


def news_summary(result: NewsResult) -> str:
    return f"{result.written} notes from {result.fetched} of {result.due} players with new ones."


def news_problems(result: NewsResult | None) -> list[str]:
    """What the phone hears when some news is missing: counts and kinds only (ADR 0011)."""
    if result is None or (result.failure is None and not result.waiting):
        return []
    why = "time ran out" if result.failure is None else result.failure.describe
    behind = result.failed + result.waiting
    who = f"for {behind} player{'s' if behind != 1 else ''} " if behind else ""
    return [f"player news is missing {who}({why}); the next run tries again"]
