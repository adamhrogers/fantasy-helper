"""Who was in which slot when each game tipped, for a platform that only ever shows its lineup as
it is now (Sleeper, ADR 0072).

ESPN answers for any past day, so ingest asks it the next morning. Sleeper doesn't, so the check
that runs every 15 minutes (`pipeline/watch.py`) saves the league's rosters as they stand, and the
next morning's ingest puts the day together from those saves: each player where he was in the first
save after his own game's listed start. A slot can't be changed once a game has started, and in a
lock-in league a starter can be benched again after it, so the first save after the start is
closer to the truth than a later one. With none in the half hour after it, the last save before
the start stands in, and the day says how many of its games had only an old one.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.league import NON_STARTING_SLOTS, League
from fantasy_helper.domain.records import RosterEntryRecord
from fantasy_helper.identity.crosswalk import Resolver
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.storage.raw_store import RawStore, fetched_at_from_key
from fantasy_helper.storage.repositories import nba, players

log = get_logger(__name__)

# How long after a game's listed start a save still shows who started it, and how long before it a
# save may be without being called old. Two of the 15-minute checks.
NEAR_TIP = timedelta(minutes=30)
# The saves that can speak for a day: up to 5 AM Eastern, before the next morning's own ingest.
DAY_OVER = time(5)


@dataclass(frozen=True)
class TipLineups:
    entries: list[tuple[RosterEntryRecord, UUID]]
    unresolved_starters: frozenset[str]  # the teams with a starter identity doesn't know
    games: int
    old_saves: int  # games whose nearest save is from more than NEAR_TIP before the start


def saves_on(
    store: RawStore, league: League, day: date, dataset: str = "rosters"
) -> list[tuple[datetime, str]]:
    """(when, key) of each time the league's rosters (or another answer) were saved that day,
    oldest first."""
    start = datetime.combine(day, time(0), NBA_TIMEZONE)
    end = datetime.combine(day + timedelta(days=1), DAY_OVER, NBA_TIMEZONE)
    source, dataset = league.platform.value, f"leagues/{league.external_id}/{dataset}"
    # An Eastern day runs into the next UTC day, and the store files by UTC day.
    keys = [k for d in (day, day + timedelta(days=1)) for k in store.keys_on(source, dataset, d)]
    return sorted((at, k) for k in keys if start <= (at := fetched_at_from_key(k)) < end)


def save_at_tip(
    saves: Sequence[tuple[datetime, str]], tip: datetime
) -> tuple[datetime, str] | None:
    """The save that shows who started a game: the first in the half hour from its listed start,
    else the last before it. None when every save is from later than that."""
    after = next((s for s in saves if tip <= s[0] <= tip + NEAR_TIP), None)
    return after or next((s for s in reversed(saves) if s[0] < tip), None)


def tip_lineups(
    session: Session,
    store: RawStore,
    league: League,
    day: date,
    resolver: Resolver,
    entries_of: Callable[[Any], list[RosterEntryRecord]],
) -> TipLineups | None:
    """The day's lineups, each player as of his own game. A player with no game that day is where
    the last save used has him, and one on nobody's team in his save is left out. None when the
    day had no games or a game has no save to go by: then what is stored stays."""
    games = nba.games_between(session, league.season, day, day)
    saves = saves_on(store, league, day)
    if not games or not saves:
        return None
    tips: dict[UUID, datetime] = {}
    team_tip: dict[str, datetime] = {}
    used: dict[datetime, tuple[datetime, str]] = {}  # tip -> the save that speaks for it
    for game_id, tip, _, home, away in games:
        save = save_at_tip(saves, tip)
        if save is None:
            return None
        used[tip], tips[game_id] = save, tip
        team_tip[home] = team_tip[away] = tip
    last = max(used.values())

    by_save: dict[str, list[tuple[RosterEntryRecord, UUID | None]]] = {}
    for _, key in set(used.values()):
        entries = entries_of(json.loads(store.get(key)))
        if not entries:  # not a league's rosters: an outage's empty answer
            log.warning("empty_lineup_save", day=day.isoformat())
            return None
        by_save[key] = [(e, resolver.resolve(e.player)) for e in entries]
    ids = sorted({pid for rows in by_save.values() for _, pid in rows if pid is not None})
    teams = players.names_and_teams(session, ids)
    # The box score knows which game he was part of, even if he has been traded since.
    in_game = nba.games_of(session, day, ids)

    def save_for(pid: UUID) -> str:
        game = in_game.get(pid)
        tip = tips.get(game) if game is not None else None
        if tip is None:
            tip = team_tip.get(teams[pid][1] or "") if pid in teams else None
        return (used[tip] if tip is not None else last)[1]

    chosen = {
        pid: (entry, pid)
        for key, rows in by_save.items()
        for entry, pid in rows
        if pid is not None and save_for(pid) == key
    }
    return TipLineups(
        entries=list(chosen.values()),
        # In any of the saves: which game an unknown player's was can't be said.
        unresolved_starters=frozenset(
            e.team_external_id
            for rows in by_save.values()
            for e, pid in rows
            if pid is None and e.slot not in NON_STARTING_SLOTS
        ),
        games=len(games),
        old_saves=sum(
            1 for _, tip, _, _, _ in games if tip - used[tip][0] > NEAR_TIP
        ),
    )  # fmt: skip
