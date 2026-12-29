"""What the app thinks of one player, in plain stats: what a take about him argues with (ADR 0013).

It is the estimate behind the rest of season adds (`engine.season_value`, ADR 0061), worked out per
stat instead of in one league's value, because a take is about a player in every league.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.stats import Stat, StatLine
from fantasy_helper.engine.season_value import fringe, rest_of_season
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.tables import stat_line

SHOWN = (
    Stat.MINUTES, Stat.POINTS, Stat.REBOUNDS, Stat.ASSISTS, Stat.STEALS, Stat.BLOCKS,
    Stat.THREES_MADE,
)  # fmt: skip


@dataclass(frozen=True)
class PlayerNumbers:
    """Per game, one entry for each of `SHOWN`."""

    games: int  # played this season
    so_far: Mapping[Stat, float] | None  # his average. None before his first game
    expected: Mapping[Stat, float] | None  # from here on. None with nothing to go on
    projection: Literal["espn", "stand_in"] | None  # what `expected` adds to his own games


def load(session: Session, player_id: UUID, *, now: datetime) -> PlayerNumbers:
    """Nothing at all once the season's last game has started."""
    season = nba.season_under_way(session, now)
    if season is None:
        return PlayerNumbers(0, None, None, None)
    games = [
        _shown(stat_line(row)) for row in nba.box_scores(session, season, [player_id]) if row.played
    ]
    source, projection = _projection(session, player_id, now=now, stand_in=bool(games))
    return PlayerNumbers(
        games=len(games),
        so_far=_by_stat(
            {stat: sum(game[stat] for game in games) / len(games) for stat in SHOWN}
            if games else None
        ),
        expected=_by_stat(rest_of_season(games, projection)),
        projection=source,
    )  # fmt: skip


def _projection(
    session: Session, player_id: UUID, *, now: datetime, stand_in: bool
) -> tuple[Literal["espn", "stand_in"] | None, dict[str, float] | None]:
    """ESPN's for the season. A player it doesn't project is taken to be like the least of those
    it does, as in the adds, but only to go with games of his own (`stand_in`)."""
    snapshot = nba.latest_projection_snapshot(
        session, Provider.ESPN, ProjectionScope.SEASON, None, now
    )
    if snapshot is None:
        return None, None
    if his := nba.projection_rows(session, snapshot, [player_id]):
        return "espn", _shown(stat_line(his[0]))
    if not stand_in:
        return None, None
    everyone = [_shown(stat_line(row)) for row in nba.projection_rows(session, snapshot)]
    return "stand_in", fringe(everyone)


def _shown(line: StatLine) -> dict[str, float]:
    return {stat: line.get(stat, 0.0) for stat in SHOWN}


def _by_stat(line: Mapping[str, float] | None) -> dict[Stat, float] | None:
    return {stat: line[stat] for stat in SHOWN} if line else None
