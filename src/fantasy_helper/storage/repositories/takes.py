"""The user's takes (ADR 0013): insert once, never edit (a trigger enforces it). Every function
takes the user: a request can only ever touch its own user's takes."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, aliased

from fantasy_helper.domain.player import IdSource
from fantasy_helper.domain.takes import Direction, Horizon, SavedTake, Take
from fantasy_helper.storage.repositories import nba, players
from fantasy_helper.storage.tables import PlayerRow, TakeRow


class UnknownPlayerError(ValueError):
    """No such player."""


class UnknownTakeError(ValueError):
    """The take to replace doesn't exist, or is someone else's (the two look the same)."""


class DifferentPlayerError(ValueError):
    """The take to replace is about another player."""


class AlreadyReplacedError(ValueError):
    """The take to replace was already replaced by another one."""


class TakeIdUsedError(ValueError):
    """The id already belongs to a take that says something else."""


def save(session: Session, take: Take) -> SavedTake:
    """Save a take, or a replacement for an earlier one (`supersedes_id`). Idempotent: the same
    take sent again under its id returns the saved one, with its first time."""
    # Held until the commit, so the player can't be merged into another one in between.
    player_exists = (
        session.scalar(
            select(PlayerRow.id)
            .where(PlayerRow.id == take.player_id)
            .with_for_update(read=True, key_share=True)
        )
        is not None
    )
    if earlier := _saved(session, take.user_id, take.id):
        return _same_take(earlier[0], take, player_exists=player_exists)
    if not player_exists:
        raise UnknownPlayerError
    if take.supersedes_id is not None:
        replaced_player = session.scalar(
            select(TakeRow.player_id).where(
                TakeRow.user_id == take.user_id, TakeRow.id == take.supersedes_id
            )
        )
        if replaced_player is None:
            raise UnknownTakeError
        if replaced_player != take.player_id:
            raise DifferentPlayerError
    # One statement decides both races: the same id sent twice, and two replacements of one take.
    # The loser waits for the winner's commit, inserts nothing, and is answered from what's saved.
    session.execute(
        pg_insert(TakeRow)
        .values(
            id=take.id,
            user_id=take.user_id,
            player_id=take.player_id,
            created_at=take.created_at,
            direction=None if take.direction is None else take.direction.value,
            horizon_days=None if take.horizon is None else int(take.horizon),
            season=take.season,
            conviction=take.conviction,
            text=take.text,
            supersedes_id=take.supersedes_id,
        )
        .on_conflict_do_nothing()
    )
    saved = _saved(session, take.user_id, take.id)
    if saved:
        return _same_take(saved[0], take, player_exists=True)
    if session.scalar(select(TakeRow.id).where(TakeRow.id == take.id)) is not None:
        raise TakeIdUsedError  # another user's: refused, and nothing about it is said
    raise AlreadyReplacedError


def _same_take(saved: SavedTake, sent: Take, *, player_exists: bool) -> SavedTake:
    """The saved take, if `sent` is that take sent again. A player who no longer exists was
    merged into another one since, and the saved take moved with him: still the same take."""
    now: dict[str, object] = {"created_at": saved.take.created_at}
    if not player_exists:
        now["player_id"] = saved.take.player_id
    if saved.take != sent.model_copy(update=now):
        raise TakeIdUsedError
    return saved


def saved_season(session: Session, user_id: UUID, take_id: UUID) -> int | None:
    """The season this user's take was saved for, so sending it again after that season's last
    game still finds the same take. None for a take that isn't saved, or that holds for days."""
    return session.scalar(
        select(TakeRow.season).where(TakeRow.user_id == user_id, TakeRow.id == take_id)
    )


def list_for_user(session: Session, user_id: UUID) -> list[SavedTake]:
    """All of this user's takes, newest first, the replaced ones included (both get graded)."""
    return _saved(session, user_id)


def _saved(session: Session, user_id: UUID, take_id: UUID | None = None) -> list[SavedTake]:
    newer = aliased(TakeRow)
    query = (
        select(TakeRow, PlayerRow.full_name, newer.id)
        .join(PlayerRow, PlayerRow.id == TakeRow.player_id)
        .outerjoin(newer, newer.supersedes_id == TakeRow.id)
        .where(TakeRow.user_id == user_id)
        .order_by(TakeRow.created_at.desc(), TakeRow.id)
    )
    if take_id is not None:
        query = query.where(TakeRow.id == take_id)
    found = [(_to_domain(row), name, newer_id) for row, name, newer_id in session.execute(query)]
    espn = players.external_ids(session, list({t.player_id for t, _, _ in found}), IdSource.ESPN)
    seasons = {t.season for t, _, _ in found if t.season is not None}
    last_tips = {season: nba.season_last_tip(session, season) for season in seasons}
    return [
        SavedTake(
            take=take,
            player_name=name,
            espn_id=espn.get(take.player_id),
            season_last_tip=None if take.season is None else last_tips[take.season],
            superseded_by_id=newer_id,
        )
        for take, name, newer_id in found
    ]


def _to_domain(row: TakeRow) -> Take:
    return Take(
        id=row.id,
        user_id=row.user_id,
        player_id=row.player_id,
        created_at=row.created_at,
        direction=None if row.direction is None else Direction(row.direction),
        horizon=None if row.horizon_days is None else Horizon(row.horizon_days),
        season=row.season,
        conviction=row.conviction,
        text=row.text,
        supersedes_id=row.supersedes_id,
    )
