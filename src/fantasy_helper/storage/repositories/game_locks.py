"""Locks the user recorded in the app (ADR 0034). The functions the API uses take the user, so a
request can only ever touch its own locks; the pipeline reads by league."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import League
from fantasy_helper.domain.locks import GameLock
from fantasy_helper.domain.recommendations import lock_or_pass_key
from fantasy_helper.storage.tables import GameLockRow, NbaGameRow, PlayerRow, RecommendationRow


class UnknownGameOrPlayerError(ValueError):
    """The player doesn't exist, or the game isn't in this league's season."""


def _to_domain(row: GameLockRow) -> GameLock:
    return GameLock(
        league_id=row.league_id,
        player_id=row.player_id,
        game_id=row.game_id,
        locked_at=row.locked_at,
    )


def lock(
    session: Session, user_id: UUID, league: League, player_id: UUID, game_id: UUID, *, at: datetime
) -> GameLock:
    """Record that the user locked this player's game. Idempotent: a second tap keeps the first
    time. The league must be the user's (the caller checks, this refuses to cross users too)."""
    if league.user_id != user_id:
        raise UnknownGameOrPlayerError("not this user's league")
    game_season = session.scalar(select(NbaGameRow.season).where(NbaGameRow.id == game_id))
    player_known = session.scalar(select(PlayerRow.id).where(PlayerRow.id == player_id))
    if game_season != league.season or player_known is None:
        raise UnknownGameOrPlayerError("unknown player, or a game from another season")
    call_id = session.scalar(
        select(RecommendationRow.id).where(
            RecommendationRow.league_id == league.id,
            RecommendationRow.dedupe_key == lock_or_pass_key(player_id, game_id),
        )
    )
    # One statement: a repeated tap changes nothing (league_id is set to itself) but still
    # returns the existing row, so a concurrent undo can't leave the re-read empty. The columns
    # come back as values, not through the session, so no stale copy is returned.
    insert = pg_insert(GameLockRow).values(
        id=uuid4(),
        user_id=user_id,
        league_id=league.id,
        player_id=player_id,
        game_id=game_id,
        recommendation_id=call_id,
        locked_at=at,
    )
    row = session.execute(
        insert.on_conflict_do_update(
            index_elements=["league_id", "player_id", "game_id"],
            set_={"league_id": insert.excluded.league_id},
        ).returning(
            GameLockRow.league_id, GameLockRow.player_id, GameLockRow.game_id, GameLockRow.locked_at
        )
    ).one()
    return GameLock(
        league_id=row.league_id, player_id=row.player_id, game_id=row.game_id,
        locked_at=row.locked_at,
    )  # fmt: skip


def unlock(session: Session, user_id: UUID, league_id: UUID, player_id: UUID, game_id: UUID) -> int:
    """Undo a tap. Scoped to the user: another user's lock is never touched."""
    result = session.execute(
        delete(GameLockRow)
        .where(
            GameLockRow.user_id == user_id,
            GameLockRow.league_id == league_id,
            GameLockRow.player_id == player_id,
            GameLockRow.game_id == game_id,
        )
        .returning(GameLockRow.id)
    )
    return len(result.all())


def recent_for_user(session: Session, user_id: UUID, since: datetime) -> list[GameLock]:
    """This user's locks recorded since `since`, oldest first: what the open cards can refer to
    (a card's game is at most a week old)."""
    rows = session.scalars(
        select(GameLockRow)
        .where(GameLockRow.user_id == user_id, GameLockRow.locked_at >= since)
        .order_by(GameLockRow.locked_at, GameLockRow.id)
    )
    return [_to_domain(row) for row in rows]


def for_league_since(session: Session, league_id: UUID, since: datetime) -> list[GameLock]:
    """A league's locks recorded since `since`, oldest first: the pipeline's read (the week's
    games are matched to these by id, so `since` only has to be no later than the week's start)."""
    rows = session.scalars(
        select(GameLockRow)
        .where(GameLockRow.league_id == league_id, GameLockRow.locked_at >= since)
        .order_by(GameLockRow.locked_at, GameLockRow.id)
    )
    return [_to_domain(row) for row in rows]
