from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import League, Platform
from fantasy_helper.storage.tables import LeagueRow


def _to_domain(row: LeagueRow) -> League:
    return League(
        id=row.id,
        user_id=row.user_id,
        platform=Platform(row.platform),
        external_id=row.external_id,
        season=row.season,
        name=row.name,
        my_team_external_id=row.my_team_external_id,
    )


def upsert(session: Session, league: League) -> tuple[League, bool]:
    """Insert, or refresh the name and team of a league already added. Returns (league, created)."""
    row = session.scalar(
        select(LeagueRow).where(
            LeagueRow.user_id == league.user_id,
            LeagueRow.platform == league.platform.value,
            LeagueRow.external_id == league.external_id,
            LeagueRow.season == league.season,
        )
    )
    if row is None:
        row = LeagueRow(
            id=league.id,
            user_id=league.user_id,
            platform=league.platform.value,
            external_id=league.external_id,
            season=league.season,
            name=league.name,
            my_team_external_id=league.my_team_external_id,
        )
        session.add(row)
        session.flush()
        return _to_domain(row), True
    row.name = league.name
    row.my_team_external_id = league.my_team_external_id
    session.flush()
    return _to_domain(row), False


def rename(session: Session, league_id: UUID, name: str) -> None:
    """Take the name the platform shows now (its commissioner can change it any time)."""
    session.execute(
        update(LeagueRow).where(LeagueRow.id == league_id, LeagueRow.name != name).values(name=name)
    )


def list_for_user(session: Session, user_id: UUID) -> list[League]:
    rows = session.scalars(
        select(LeagueRow)
        .where(LeagueRow.user_id == user_id)
        .order_by(LeagueRow.platform, LeagueRow.name)
    )
    return [_to_domain(row) for row in rows]


def get_for_user(session: Session, user_id: UUID, league_id: UUID) -> League | None:
    """One of this user's leagues, or None: someone else's league is never found."""
    row = session.scalar(
        select(LeagueRow).where(LeagueRow.id == league_id, LeagueRow.user_id == user_id)
    )
    return _to_domain(row) if row is not None else None
