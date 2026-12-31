"""The check that runs every 15 minutes from 10 AM to 11 PM Eastern (ADR 0072).

It saves each Sleeper league's rosters as they stand, because Sleeper never shows a past lineup:
the next morning's ingest reads who started each game from these saves (`tip_lineups.py`).
This part writes nothing to the database; `live_check.py` is the part that does (ADR 0073).

It also starts the evening snapshot, whose own schedule it took over: Google gives three free ones.
A failed check must not cost a snapshot (ADR 0014), so every check from 17:16 until 19:00 starts
it while any file of it is still missing.
"""

import json
from collections.abc import Sequence
from datetime import UTC, datetime, time

import httpx

from fantasy_helper.adapters.sleeper import league as sleeper_league
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.league import League, Platform
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.ingest import keep
from fantasy_helper.pipeline.retry import classify_exception
from fantasy_helper.pipeline.snapshot import DATASETS, SnapshotSet
from fantasy_helper.pipeline.tip_lineups import NEAR_TIP
from fantasy_helper.storage.raw_store import RawStore, fetched_at_from_key

log = get_logger(__name__)

# The evening set is due from 17:15 Eastern. The 17:01 check comes before it, and after 19:00 the
# games have started, so it would no longer be a picture from before them.
EVENING_FROM, EVENING_UNTIL = time(17, 15), time(19)
EVENING_SAVES_FROM = time(17)  # a set started by hand a little early counts


def evening_snapshot_due(store: RawStore, now: datetime) -> bool:
    """True when it's time for the evening snapshot and some file of it hasn't been saved. A run
    that saved only a part is started again: a second copy does no harm, a missing one can't be
    made up. A file that was saved but looks wrong counts, kept as evidence."""
    local = now.astimezone(NBA_TIMEZONE)
    if not EVENING_FROM <= local.time() < EVENING_UNTIL:
        return False
    since = datetime.combine(local.date(), EVENING_SAVES_FROM, NBA_TIMEZONE)
    day = since.astimezone(UTC).date()
    return any(
        not any(fetched_at_from_key(key) >= since for key in store.keys_on(d.source, d.name, day))
        for d in DATASETS
        if SnapshotSet.EVENING in d.sets
    )


def lineups_can_change(tips: Sequence[datetime], now: datetime) -> bool:
    """Whether a save now can still show who starts one of today's games."""
    return any(tip + NEAR_TIP >= now for tip in tips)


def save_lineups(
    client: httpx.Client, store: RawStore, leagues: Sequence[League], now: datetime
) -> tuple[int, list[str]]:
    """(leagues saved, why each other one wasn't). One failing never stops the rest."""
    saved, problems = 0, []
    for league in leagues:
        if league.platform is not Platform.SLEEPER:  # ESPN shows any past day's lineup
            continue
        try:
            answer = sleeper_league.fetch_rosters(client, league.external_id, asked_at=now)
            teams = json.loads(answer.body)
            if not isinstance(teams, list) or not teams:
                raise ValueError("Sleeper returned no teams")
            keep(store, league, answer)
            saved += 1
        except Exception as exc:
            kind = classify_exception(exc)
            log.error("lineup_not_saved", kind=kind.value, error=type(exc).__name__)
            problems.append(kind.describe)
    return saved, problems
