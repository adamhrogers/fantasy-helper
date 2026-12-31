"""Player news as the providers wrote it (ADR 0058)."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from fantasy_helper.domain.records import NewsRecord
from fantasy_helper.storage.tables import PlayerNewsRow

CHUNK = 500
# What a correction replaces. The date too: a reissued note would look older than ESPN says, and
# its player would be asked about every morning.
CORRECTED = ("headline", "body", "published_at", "modified_at")


def save(
    session: Session,
    *,
    provider: str,
    season: int,
    seen_at: datetime,
    rows: Sequence[tuple[NewsRecord, UUID]],
) -> int:
    """Add new notes and take the provider's corrections. An older copy never overwrites a newer
    one, and an unchanged note is left alone. Returns how many rows were written."""
    values = {
        r.external_id: {
            "provider": provider, "external_id": r.external_id, "player_id": player_id,
            "season": season, "headline": _clean(r.headline),
            "body": None if r.body is None else _clean(r.body),
            "published_at": r.published_at, "modified_at": r.modified_at, "first_seen_at": seen_at,
        }
        for r, player_id in rows
    }  # fmt: skip
    batch = list(values.values())
    written = 0
    for start in range(0, len(batch), CHUNK):
        stmt = pg_insert(PlayerNewsRow).values(batch[start : start + CHUNK])
        result = session.execute(
            stmt.on_conflict_do_update(
                index_elements=["provider", "external_id"],
                set_={c: stmt.excluded[c] for c in CORRECTED},
                where=PlayerNewsRow.modified_at < stmt.excluded.modified_at,
            ).returning(PlayerNewsRow.external_id)
        )
        written += len(result.all())
    return written


def latest_published(session: Session, provider: str) -> dict[UUID, datetime]:
    """When each player's newest saved note was published."""
    rows = session.execute(
        select(PlayerNewsRow.player_id, func.max(PlayerNewsRow.published_at))
        .where(PlayerNewsRow.provider == provider)
        .group_by(PlayerNewsRow.player_id)
    )
    return {player_id: at for player_id, at in rows}


def newest(
    session: Session, player_ids: Sequence[UUID], *, as_of: datetime, season: int, limit: int
) -> dict[UUID, list[PlayerNewsRow]]:
    """Each player's newest notes published by then, newest first."""
    out: dict[UUID, list[PlayerNewsRow]] = {}
    rows = session.scalars(
        select(PlayerNewsRow)
        .where(
            PlayerNewsRow.player_id.in_(player_ids),
            PlayerNewsRow.season == season,
            PlayerNewsRow.published_at <= as_of,
        )
        .order_by(PlayerNewsRow.published_at.desc(), PlayerNewsRow.external_id)
    )
    for row in rows:
        kept = out.setdefault(row.player_id, [])
        if len(kept) < limit:
            kept.append(row)
    return out


def _clean(text: str) -> str:
    return text.replace("\x00", "").strip()  # Postgres text can't hold a NUL
