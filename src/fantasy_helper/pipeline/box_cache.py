"""The season's box scores, from a copy in the raw store when it's still right (ADR 0074).

Recalculating a league needs all of them, about 8 MB from the database by New Year and twice that
by April. Doing it from the database ten times a day would use up the free plan's monthly traffic.
They only change when a run loads new ones, and reading the raw store is free. The copy is made by
the app, not received, so it has its own source name, and it can be deleted at any time.
"""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.observability.logs import get_logger
from fantasy_helper.storage.raw_store import RawStore
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.tables import PlayerGameStatRow

log = get_logger(__name__)
SOURCE = "app"
_COLUMNS = [c.name for c in PlayerGameStatRow.__table__.columns if c.name != "updated_at"]
_READ: dict[str, Callable[[Any], Any]] = {
    "player_id": UUID,
    "game_id": UUID,
    "game_date": date.fromisoformat,
}


def season_box_scores(
    session: Session, store: RawStore, season: int, now: datetime
) -> list[PlayerGameStatRow]:
    """`nba.box_scores` for everyone. The rows aren't in the session, so changing one saves
    nothing."""
    mark = nba.box_scores_mark(session, season)
    dataset = f"box_scores/{season}"
    try:
        saved = _saved(store, dataset, mark, now)
    except Exception as exc:  # a copy that can't be read costs a slower check, nothing else
        log.warning("box_cache_unreadable", error=type(exc).__name__)
        saved = None
    if saved is not None:
        return saved
    rows = nba.box_scores(session, season)
    body = json.dumps([[getattr(r, c) for c in _COLUMNS] for r in rows], default=str).encode()
    try:
        store.put(
            source=SOURCE,
            dataset=dataset,
            fetched_at=now,
            body=body,
            meta={"mark": mark, "columns": _COLUMNS},
        )
    except Exception as exc:
        log.warning("box_cache_not_saved", error=type(exc).__name__)
    return rows


def _saved(
    store: RawStore, dataset: str, mark: str, now: datetime
) -> list[PlayerGameStatRow] | None:
    today = now.astimezone(UTC).date()
    keys = [
        k for d in (today - timedelta(days=1), today) for k in store.keys_on(SOURCE, dataset, d)
    ]
    if not keys:
        return None
    meta = store.meta(keys[-1])
    if meta.get("mark") != mark or meta.get("columns") != _COLUMNS:
        return None

    def row(values: list[Any]) -> PlayerGameStatRow:
        named = zip(_COLUMNS, values, strict=True)
        return PlayerGameStatRow(**{c: _READ[c](v) if c in _READ else v for c, v in named})

    return [row(values) for values in json.loads(store.get(keys[-1]))]
