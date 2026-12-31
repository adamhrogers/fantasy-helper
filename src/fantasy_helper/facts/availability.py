"""Whether a player is expected to play.

A provider's per-game row is the best word on which games he may play (an empty row means "not
expected to play"). Without one, the fallback is a per-game season average, and that alone would
project an injured player to play every game. So the latest injury status decides: OUT or SUSPENDED
means he sits.

A game that is projected for a listed player isn't sure either, so it counts at the chance that he
plays: `chance_to_play` (ADRs 0063 and 0065).
"""

from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass, field
from datetime import date, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.stats import Stat
from fantasy_helper.engine.distributions import DAY_TO_DAY_PLAYS, LONG_OUT_PLAYS, out_plays
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.tables import PlayerGameStatRow

SITTING = frozenset({InjuryStatus.OUT.value, InjuryStatus.SUSPENDED.value})


@dataclass(frozen=True)
class GameNews:
    """What the NBA's injury report says about games that haven't been played yet (ADR 0073): each
    listed player's status, game day by game day. It's about those games only, so it is never
    stored as his injury status. While it stands it goes before every provider's status."""

    games: Mapping[UUID, Mapping[date, InjuryStatus]] = field(default_factory=dict)
    # Listed only for a later game than his next one: he plays that one as if he weren't listed.
    later_only: Set[UUID] = frozenset()

    def status(self, player_id: UUID) -> InjuryStatus | None:
        """For his next game. None: it doesn't list him for that one."""
        games = self.games.get(player_id)
        return games[min(games)] if games and player_id not in self.later_only else None

    def chance(self, player_id: UUID, day: date) -> float | None:
        """That he plays that day, where the report settles it. None: it doesn't."""
        status = self.games.get(player_id, {}).get(day)
        if status is InjuryStatus.ACTIVE:
            return 1.0
        if status is InjuryStatus.DAY_TO_DAY and player_id in self.later_only:
            return DAY_TO_DAY_PLAYS
        return 0.0 if status is InjuryStatus.OUT else None

    def ruled_out(self, player_id: UUID) -> int:
        """How many games the report rules him out of."""
        return sum(s is InjuryStatus.OUT for s in self.games.get(player_id, {}).values())


NO_NEWS = GameNews()


def sitting(
    session: Session,
    player_ids: Iterable[UUID],
    *,
    as_of: datetime | None = None,
    news: GameNews = NO_NEWS,
) -> set[UUID]:
    """Players whose latest injury status is OUT or SUSPENDED (as it stood at `as_of`, when
    given)."""
    found = listings(session, player_ids, as_of=as_of, news=news)
    return {pid for pid, status in found.items() if status.value in SITTING}


def listings(
    session: Session,
    player_ids: Iterable[UUID],
    *,
    as_of: datetime | None = None,
    news: GameNews = NO_NEWS,
) -> dict[UUID, InjuryStatus]:
    """The latest injury status of each player who isn't active: the NBA's report's, else from
    whichever provider reported last. Questionable, doubtful and probable are all day to day."""
    ids = list(player_ids)
    statuses: dict[UUID, InjuryStatus] = {
        pid: InjuryStatus(s)
        for pid, s in nba.latest_injury_status(session, ids, as_of=as_of).items()
    }
    statuses |= {pid: status for pid in ids if (status := news.status(pid)) is not None}
    return {pid: status for pid, status in statuses.items() if status is not InjuryStatus.ACTIVE}


def games_missed(rows: Iterable[PlayerGameStatRow], before: date) -> dict[UUID, int]:
    """How many of his team's games each player has missed in a row up to `before`: all of them
    when he hasn't played this season. `rows` are box scores in date order."""
    missed: dict[UUID, int] = {}
    for row in rows:
        if row.game_date < before:
            missed[row.player_id] = 0 if row.played else missed.get(row.player_id, 0) + 1
    return missed


def chance_to_play(status: InjuryStatus | None, missed: int | None) -> float:
    """How likely he is to play a game that is projected for him. `missed` counts only for a player
    who is out: None means no box score this season, so he has been out for long."""
    if status is InjuryStatus.DAY_TO_DAY:
        return DAY_TO_DAY_PLAYS
    if status is None or status.value not in SITTING:
        return 1.0
    return LONG_OUT_PLAYS if missed is None else out_plays(missed)


def chances_to_play(
    session: Session,
    season: int,
    listed: Mapping[UUID, InjuryStatus],
    *,
    before: date,
    box_scores: Iterable[PlayerGameStatRow] | None = None,
    news: GameNews = NO_NEWS,
) -> dict[UUID, float]:
    """`chance_to_play` for every listed player. Anyone else plays. A game the NBA's report rules
    him out of counts as missed for the ones after it (`GameNews.chance` settles that one)."""
    out = [pid for pid, status in listed.items() if status.value in SITTING]
    if box_scores is None:
        box_scores = nba.box_scores(session, season, out) if out else ()
    missed = {pid: n + news.ruled_out(pid) for pid, n in games_missed(box_scores, before).items()}
    return {pid: chance_to_play(status, missed.get(pid)) for pid, status in listed.items()}


def season_fallback(
    season: dict[Stat, float] | None, player_id: UUID, out: set[UUID]
) -> dict[Stat, float] | None:
    """The season average for a game with no per-game row, unless he's out: then he sits ({})."""
    if player_id in out:
        return {}
    return season
