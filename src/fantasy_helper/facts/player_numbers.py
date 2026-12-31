"""What the app thinks of one player, in plain stats: what a take about him argues with (ADR 0013).

It is the estimate behind the rest of season adds (`engine.season_value`, ADR 0061), worked out per
stat, because a take is about a player in every league, and in fantasy points for the league that is
open.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.league import ScoringRules, ScoringType
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.stats import Stat, StatLine
from fantasy_helper.engine.recap import GameValue
from fantasy_helper.engine.season_value import fringe, rest_of_season
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.tables import stat_line

Parts = Callable[[StatLine], dict[str, float]]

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
    # Fantasy points for the same two, in the league asked about. None in a categories league.
    fantasy_so_far: float | None = None
    fantasy_expected: float | None = None


def load(
    session: Session, player_id: UUID, *, now: datetime, scoring: ScoringRules | None = None
) -> PlayerNumbers:
    """Nothing at all once the season's last game has started. With a points league's `scoring`,
    his fantasy points too: the same estimate its rest of season adds use."""
    season = nba.season_under_way(session, now)
    if season is None:
        return PlayerNumbers(0, None, None, None)
    today = now.astimezone(NBA_TIMEZONE).date()
    games = [
        stat_line(row)
        for row in nba.box_scores(session, season, [player_id])
        if row.played and row.game_date < today
    ]
    source, projected = _projection(session, player_id, now=now, season=season, played=bool(games))

    def numbers(parts: Parts) -> tuple[dict[str, float] | None, dict[str, float] | None]:
        """His average so far and the estimate from here on, of what `parts` makes of a game."""
        played = [parts(line) for line in games]
        average = None
        if played:
            average = {k: sum(game[k] for game in played) / len(played) for k in played[0]}
        lines = [parts(line) for line in projected]
        projection = fringe(lines) if source == "stand_in" else lines[0] if lines else None
        return average, rest_of_season(played, projection) or None

    so_far, expected = numbers(_shown)
    fantasy: tuple[dict[str, float] | None, dict[str, float] | None] = (None, None)
    if scoring is not None and scoring.scoring_type is ScoringType.POINTS:
        fantasy = numbers(GameValue.for_league(scoring, ()).parts)
    return PlayerNumbers(
        games=len(games),
        so_far=_by_stat(so_far),
        expected=_by_stat(expected),
        projection=source,
        fantasy_so_far=_total(fantasy[0]),
        fantasy_expected=_total(fantasy[1]),
    )


def _projection(
    session: Session, player_id: UUID, *, now: datetime, season: int, played: bool
) -> tuple[Literal["espn", "stand_in"] | None, list[StatLine]]:
    """ESPN's for the season. A player it doesn't project is taken to be like the least of those
    it does, as in the adds, but only to go with games of his own (`played`). Then it's the line of
    everyone who has played this season, to pick the least from. (The adds also count a league's
    own players who haven't played yet, which a page about every league can't.)"""
    snapshot = nba.latest_projection_snapshot(
        session, Provider.ESPN, ProjectionScope.SEASON, None, now
    )
    if snapshot is None:
        return None, []
    if his := nba.projection_rows(session, snapshot, [player_id]):
        return "espn", [stat_line(his[0])]
    if not played:
        return None, []
    active = nba.played_before(session, season, now.astimezone(NBA_TIMEZONE).date())
    rows = nba.projection_rows(session, snapshot, sorted(active))
    return "stand_in", [stat_line(row) for row in rows]


def _shown(line: StatLine) -> dict[str, float]:
    return {stat: line.get(stat, 0.0) for stat in SHOWN}


def _by_stat(line: Mapping[str, float] | None) -> dict[Stat, float] | None:
    return None if line is None else {stat: line[stat] for stat in SHOWN}


def _total(parts: Mapping[str, float] | None) -> float | None:
    return None if parts is None else sum(parts.values())
