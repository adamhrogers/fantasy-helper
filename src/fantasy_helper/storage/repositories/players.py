"""Canonical players and the identity crosswalk."""

from collections.abc import Collection
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Exists, delete, exists, insert, select, update
from sqlalchemy.orm import Session, aliased

from fantasy_helper.domain.records import PlayerKey, SourcePlayer
from fantasy_helper.storage.tables import (
    GameLockRow,
    InjuryObservationRow,
    LeaguePlayerValueRow,
    NbaGameRow,
    PlayerExternalIdRow,
    PlayerGameStatRow,
    PlayerNewsRow,
    PlayerRow,
    ProjectionValueRow,
    RosterEntryRow,
    TakeRow,
    TeamRow,
)


@dataclass(frozen=True)
class Link:
    player_id: UUID
    method: str


def load_links(session: Session) -> dict[tuple[str, str], Link]:
    rows = session.execute(
        select(PlayerExternalIdRow.source, PlayerExternalIdRow.external_id,
               PlayerExternalIdRow.player_id, PlayerExternalIdRow.match_method)
    )  # fmt: skip
    return {(source, ext): Link(pid, method) for source, ext, pid, method in rows}


def load_players(session: Session) -> dict[UUID, PlayerRow]:
    return {row.id: row for row in session.scalars(select(PlayerRow))}


def insert_players(session: Session, players: list[tuple[UUID, SourcePlayer]]) -> None:
    """Bulk insert new canonical players. Call before inserting links that point to them."""
    if players:
        session.execute(
            insert(PlayerRow),
            [
                {"id": player_id, "full_name": p.full_name, "nba_team": p.nba_team,
                 "positions": [pos.value for pos in p.positions]}
                for player_id, p in players
            ],
        )  # fmt: skip


def insert_links(session: Session, links: list[tuple[UUID, PlayerKey, str]]) -> None:
    if links:
        session.execute(
            insert(PlayerExternalIdRow),
            [
                {"source": key.source.value, "external_id": key.external_id,
                 "player_id": player_id, "match_method": method}
                for player_id, key, method in links
            ],
        )  # fmt: skip


def merge(session: Session, from_id: UUID, into_id: UUID, *, key: PlayerKey, method: str) -> None:
    """Fold a provisional canonical player into the one it turned out to be."""
    # A lock or take being saved for him right now holds this row: wait for it, so it's moved
    # below. One that comes later waits for us, and then finds him gone.
    session.execute(select(PlayerRow.id).where(PlayerRow.id == from_id).with_for_update())
    for table in (
        RosterEntryRow,
        ProjectionValueRow,
        InjuryObservationRow,
        PlayerNewsRow,
        PlayerGameStatRow,
    ):
        session.execute(update(table).where(table.player_id == from_id).values(player_id=into_id))
    # league_player_values is a cache (rebuilt every weekly run): drop his rows rather than move
    # them, which could collide with the real player's rows (same league, same player key).
    session.execute(delete(LeaguePlayerValueRow).where(LeaguePlayerValueRow.player_id == from_id))
    _move_locks(session, from_id, into_id)
    session.execute(update(TakeRow).where(TakeRow.player_id == from_id).values(player_id=into_id))
    session.execute(
        update(PlayerExternalIdRow)
        .where(PlayerExternalIdRow.player_id == from_id)
        .values(player_id=into_id, match_method=method)
    )
    session.flush()
    session.execute(delete(PlayerRow).where(PlayerRow.id == from_id))


def _move_locks(session: Session, from_id: UUID, into_id: UUID) -> None:
    """Locks are the user's own taps (ADR 0034), so they move with the player, never vanish. Both
    players locked on the same league and game is one lock tapped twice: keep the earlier tap,
    as a repeated tap does (ties keep the real player's)."""
    other = aliased(GameLockRow)

    def same_game_locked(by: UUID, earlier: bool) -> Exists:
        when = (
            other.locked_at < GameLockRow.locked_at
            if earlier
            else other.locked_at <= GameLockRow.locked_at
        )
        return exists().where(
            other.player_id == by,
            other.league_id == GameLockRow.league_id,
            other.game_id == GameLockRow.game_id,
            when,
        )

    session.execute(
        delete(GameLockRow).where(
            GameLockRow.player_id == from_id, same_game_locked(into_id, earlier=False)
        )
    )
    session.execute(
        delete(GameLockRow).where(
            GameLockRow.player_id == into_id, same_game_locked(from_id, earlier=True)
        )
    )
    session.execute(
        update(GameLockRow).where(GameLockRow.player_id == from_id).values(player_id=into_id)
    )


def names_and_teams(session: Session, player_ids: list[UUID]) -> dict[UUID, tuple[str, str | None]]:
    rows = session.execute(
        select(PlayerRow.id, PlayerRow.full_name, PlayerRow.nba_team).where(
            PlayerRow.id.in_(player_ids)
        )
    )
    return {pid: (name, team) for pid, name, team in rows}


def external_ids(session: Session, player_ids: list[UUID], source: str) -> dict[UUID, str]:
    """Canonical player -> that platform's ID (the first, if several link to one player)."""
    rows = session.execute(
        select(PlayerExternalIdRow.player_id, PlayerExternalIdRow.external_id).where(
            PlayerExternalIdRow.player_id.in_(player_ids), PlayerExternalIdRow.source == source
        )
    )
    out: dict[UUID, str] = {}
    for pid, ext in rows:
        out.setdefault(pid, ext)
    return out


def profiles(
    session: Session, player_ids: list[UUID]
) -> dict[UUID, tuple[str, str | None, tuple[str, ...]]]:
    """Name, NBA team and positions for each player."""
    rows = session.execute(
        select(PlayerRow.id, PlayerRow.full_name, PlayerRow.nba_team, PlayerRow.positions).where(
            PlayerRow.id.in_(player_ids)
        )
    )
    return {pid: (name, team, tuple(pos or ())) for pid, name, team, pos in rows}


def on_teams(
    session: Session, teams: Collection[str]
) -> dict[UUID, tuple[str, str | None, tuple[str, ...]]]:
    """The same, for everyone on these NBA teams."""
    return profiles(
        session, list(session.scalars(select(PlayerRow.id).where(PlayerRow.nba_team.in_(teams))))
    )


def by_name_and_team(session: Session) -> list[tuple[UUID, str, str]]:
    """(player, full name, NBA team) of everyone on a team, for a source without player IDs."""
    rows = session.execute(
        select(PlayerRow.id, PlayerRow.full_name, PlayerRow.nba_team).where(
            PlayerRow.nba_team.is_not(None)
        )
    )
    return [(pid, name, team) for pid, name, team in rows if team is not None]


def with_external_id(session: Session, source: str) -> set[UUID]:
    """Every canonical player that platform knows (its player pool)."""
    return set(
        session.scalars(
            select(PlayerExternalIdRow.player_id).where(PlayerExternalIdRow.source == source)
        )
    )


def resolve_external(session: Session, source: str, external_ids: list[str]) -> dict[str, UUID]:
    """That platform's player IDs -> canonical players, for the IDs the crosswalk knows."""
    if not external_ids:
        return {}
    rows = session.execute(
        select(PlayerExternalIdRow.external_id, PlayerExternalIdRow.player_id).where(
            PlayerExternalIdRow.source == source,
            PlayerExternalIdRow.external_id.in_(external_ids),
        )
    )
    return {ext: pid for ext, pid in rows}


@dataclass(frozen=True)
class KnownNames:
    """Every name a written draft must never type (M4 A3): plain data for the guardrails."""

    players: frozenset[str]
    teams: frozenset[str]  # fantasy team names, every league's
    codes: frozenset[str]  # NBA team codes


def known_names(session: Session) -> KnownNames:
    players = session.scalars(select(PlayerRow.full_name))
    teams = session.scalars(select(TeamRow.name))
    codes = set(session.scalars(select(PlayerRow.nba_team).where(PlayerRow.nba_team.is_not(None))))
    for home, away in session.execute(
        select(NbaGameRow.home_team, NbaGameRow.away_team).distinct()
    ):
        codes |= {home, away}
    return KnownNames(frozenset(players), frozenset(teams), frozenset(c for c in codes if c))
