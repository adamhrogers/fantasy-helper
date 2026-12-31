"""Every team's projected matchup total each morning, kept to compare with its final (ADR 0070)."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from fantasy_helper.storage.tables import TeamForecastRow


@dataclass(frozen=True)
class TeamForecast:
    team: str
    opponent: str
    points: float
    variance: float  # of the games alone


def replace_day(
    session: Session,
    league_id: UUID,
    for_date: date,
    period: int,
    forecasts: Iterable[TeamForecast],
) -> int:
    """This morning's forecasts: a rerun replaces them."""
    session.execute(
        delete(TeamForecastRow).where(
            TeamForecastRow.league_id == league_id, TeamForecastRow.for_date == for_date
        )
    )
    rows = [
        {
            "league_id": league_id, "for_date": for_date, "period": period,
            "team_external_id": f.team, "opponent_external_id": f.opponent,
            "points": f.points, "variance": f.variance,
        }
        for f in forecasts
    ]  # fmt: skip
    if rows:
        session.execute(insert(TeamForecastRow), rows)
    return len(rows)


def before(session: Session, league_id: UUID, day: date) -> Sequence[TeamForecastRow]:
    """Every forecast saved before a day, oldest first."""
    return session.scalars(
        select(TeamForecastRow)
        .where(TeamForecastRow.league_id == league_id, TeamForecastRow.for_date < day)
        .order_by(TeamForecastRow.for_date, TeamForecastRow.team_external_id)
    ).all()
