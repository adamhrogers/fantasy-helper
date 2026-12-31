"""Whether a player is expected to play.

A provider's per-game row is the best word on which games he may play (an empty row means "not
expected to play"). Without one, the fallback is a per-game season average, and that alone would
project an injured player to play every game. So the latest injury status decides: OUT or SUSPENDED
means he sits.

A game that is projected for a listed player isn't sure either, so it counts at the chance that he
plays: `chance_to_play` (ADRs 0063 and 0065).
"""

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.stats import Stat
from fantasy_helper.engine.distributions import DAY_TO_DAY_PLAYS, LONG_OUT_PLAYS, out_plays
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.tables import PlayerGameStatRow

SITTING = frozenset({InjuryStatus.OUT.value, InjuryStatus.SUSPENDED.value})


def sitting(
    session: Session, player_ids: Iterable[UUID], *, as_of: datetime | None = None
) -> set[UUID]:
    """Players whose latest injury status, from any provider, is OUT or SUSPENDED (as it stood
    at `as_of`, when given)."""
    statuses = nba.latest_injury_status(session, player_ids, as_of=as_of)
    return {pid for pid, status in statuses.items() if status in SITTING}


def listings(session: Session, player_ids: Iterable[UUID]) -> dict[UUID, InjuryStatus]:
    """The latest injury status, from any provider, of each player who isn't active. Questionable,
    doubtful and probable are all stored as day to day."""
    statuses = nba.latest_injury_status(session, player_ids)
    return {pid: InjuryStatus(s) for pid, s in statuses.items() if s != InjuryStatus.ACTIVE}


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
) -> dict[UUID, float]:
    """`chance_to_play` for every listed player. Anyone else plays."""
    out = [pid for pid, status in listed.items() if status.value in SITTING]
    if box_scores is None:
        box_scores = nba.box_scores(session, season, out) if out else ()
    missed = games_missed(box_scores, before)
    return {pid: chance_to_play(status, missed.get(pid)) for pid, status in listed.items()}


def season_fallback(
    season: dict[Stat, float] | None, player_id: UUID, out: set[UUID]
) -> dict[Stat, float] | None:
    """The season average for a game with no per-game row, unless he's out: then he sits ({})."""
    if player_id in out:
        return {}
    return season
