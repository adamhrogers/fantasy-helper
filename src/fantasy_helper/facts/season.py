"""Facts for the rest of season view (ADR 0061): what each of my players and every free agent is
worth a game from here on, in the league's own value.

Who is judged is the same on both sides: at least `MIN_GAMES` games this season and one in the last
`IDLE_DAYS` days. A free agent who isn't is left out and counted, with the reason. One of my players
who isn't is never suggested as a drop, so a star who is hurt can't be. A free agent listed out or
suspended is left out too.

The projection is ESPN's. Sleeper's season "projection" turned out to be the player's average so
far from the second week of the season on, so it adds nothing to his own games (ADR 0061).
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.player import Position
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.engine.recap import GameValue, league_sd
from fantasy_helper.engine.season_value import Outlook, fringe, rest_of_season
from fantasy_helper.facts.availability import NO_NEWS, GameNews, sitting
from fantasy_helper.facts.lock_in import MissingFactsError
from fantasy_helper.facts.weekly import BENCHED, IR, WeeklySheet
from fantasy_helper.storage.repositories import league_data, nba, players
from fantasy_helper.storage.tables import PlayerGameStatRow, stat_line

MIN_GAMES = 3
IDLE_DAYS = 10  # long enough for the All-Star break
FIRST_DAYS = 21  # nothing is judged in the season's first three weeks: it wasn't tested there
LAST_SHOWN = 3  # the added player's last few games, for the card


@dataclass(frozen=True)
class SeasonPlayer:
    name: str
    outlook: Outlook
    games: tuple[float, ...]  # his games this season in the league's value, oldest first

    @property
    def average(self) -> float:
        return sum(self.games) / len(self.games) if self.games else 0.0


@dataclass(frozen=True)
class LeftOut:
    """Free agents who played this season and weren't judged."""

    hurt: int = 0
    few_games: int = 0
    idle: int = 0
    unmatched: int = 0  # not matched to a player on this platform, so he can't be added


@dataclass(frozen=True)
class SeasonSheet:
    day: date  # the morning, in the NBA's time zone
    points: bool
    mine: tuple[SeasonPlayer, ...]  # my active roster
    droppable: frozenset[UUID]
    free_agents: tuple[SeasonPlayer, ...]
    left_out: LeftOut
    spread: float  # the typical player's game-to-game standard deviation
    projection_snapshot_id: UUID
    last_tip_utc: datetime  # the season's last game


def load_season(
    session: Session,
    ws: WeeklySheet,
    *,
    now: datetime,
    box_scores: Sequence[PlayerGameStatRow],
    keep: frozenset[UUID] = frozenset(),
    news: GameNews = NO_NEWS,
) -> SeasonSheet | None:
    """None in the season's first `FIRST_DAYS` days, or before the schedule is loaded. `keep` is
    never suggested as a drop: the players this morning's calls say to lock."""
    league, scoring = ws.league, ws.rules.scoring
    today = now.astimezone(NBA_TIMEZONE).date()
    opening = nba.season_start(session, league.season)
    last_tip = nba.season_last_tip(session, league.season)
    if opening is None or last_tip is None or today < opening + timedelta(days=FIRST_DAYS):
        return None

    rows = sorted(
        (r for r in box_scores if r.played and r.game_date < today), key=lambda r: r.game_date
    )
    value = GameValue.for_league(scoring, [stat_line(r) for r in rows])
    games: dict[UUID, list[dict[str, float]]] = defaultdict(list)
    last_day: dict[UUID, date] = {}
    for r in rows:
        games[r.player_id].append(value.parts(stat_line(r)))
        last_day[r.player_id] = r.game_date

    rosters = league_data.latest_rosters(session, league.id)
    rostered = {pid for _, pid, _ in rosters}
    mine = [pid for team, pid, slot in rosters if team == league.my_team_external_id and slot != IR]
    pool = players.with_external_id(session, league.platform.value)
    free = [pid for pid in games if pid in pool and pid not in rostered]
    ids = [*mine, *free]
    profiles = players.profiles(session, ids)
    snapshot = nba.latest_projection_snapshot(
        session, Provider.ESPN, ProjectionScope.SEASON, None, now
    )
    projected = {
        row.player_id: value.parts(stat_line(row))
        for row in (
            nba.projection_rows(session, snapshot, sorted({*games, *mine})) if snapshot else ()
        )
    }
    if snapshot is None or not projected:
        raise MissingFactsError("no ESPN season projections loaded yet")
    unprojected = fringe(list(projected.values()))
    hurt = sitting(session, free, news=news)

    def enough(pid: UUID) -> bool:
        return len(games.get(pid, ())) >= MIN_GAMES

    def recent(pid: UUID) -> bool:
        return pid in last_day and last_day[pid] >= today - timedelta(days=IDLE_DAYS)

    def player(pid: UUID) -> SeasonPlayer:
        name, _, positions = profiles[pid]
        parts = rest_of_season(games.get(pid, []), projected.get(pid, unprojected))
        return SeasonPlayer(
            name=name,
            outlook=Outlook(pid, tuple(Position(p) for p in positions), parts),
            games=tuple(sum(g.values()) for g in games.get(pid, ())),
        )

    left_out: dict[str, int] = defaultdict(int)
    left_out["unmatched"] = len(games.keys() - pool - rostered)
    judged = []
    for pid in sorted(free):
        if pid in hurt:
            left_out["hurt"] += 1
        elif not enough(pid):
            left_out["few_games"] += 1
        elif not recent(pid):
            left_out["idle"] += 1
        else:
            judged.append(player(pid))
    # His score for the week, which dropping him could throw away: a lock already tapped, or a
    # starter's last game of the week while it can still be locked.
    counts = {
        p.player_id
        for p in ws.mine.players
        if p.locked_points is not None
        or (p.lockable_points is not None and not p.week.games and p.slot not in BENCHED)
    }
    return SeasonSheet(
        day=today,
        points=value.is_points,
        mine=tuple(player(pid) for pid in sorted(mine)),
        droppable=frozenset(
            pid for pid in mine if enough(pid) and recent(pid) and pid not in counts | keep
        ),
        free_agents=tuple(judged),
        left_out=LeftOut(**left_out),
        spread=league_sd([[sum(g.values()) for g in h] for h in games.values()]),
        projection_snapshot_id=snapshot,
        last_tip_utc=last_tip,
    )
