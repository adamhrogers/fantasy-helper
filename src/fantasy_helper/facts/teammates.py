"""Which regulars on a player's NBA team may not play: the room in the rotation he could have.

Only players who have played this season are looked at. One who hasn't played at all changes
nothing about the minutes his teammates already get.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.facts.availability import SITTING
from fantasy_helper.storage.tables import PlayerGameStatRow

BIG_MINUTES = 20  # a teammate who plays less isn't worth a line when he's hurt
NOT_PLAYING = SITTING | {InjuryStatus.DAY_TO_DAY.value}


@dataclass(frozen=True)
class MissingTeammate:
    name: str
    status: str
    note: str | None  # the provider's: what is hurt
    minutes: float  # his average in the games he played
    missed: int  # his team's games in a row, up to its last one


def may_not_play(
    player_id: UUID,
    team: str | None,
    *,
    past: Mapping[UUID, Sequence[PlayerGameStatRow]],
    profiles: Mapping[UUID, tuple[str, str | None, tuple[str, ...]]],
    health: Mapping[UUID, tuple[str, str | None]],
) -> list[MissingTeammate]:
    """Teammates listed out, suspended or day to day who average `BIG_MINUTES` or more, the one
    who plays most first. `past` is each player's box scores this season, oldest first, the games
    he sat out included."""
    found = []
    for mate, rows in past.items():
        if mate == player_id or not team or mate not in profiles or profiles[mate][1] != team:
            continue
        if mate not in health or health[mate][0] not in NOT_PLAYING:
            continue
        minutes = [float(r.minutes or 0) for r in rows if r.played]
        average = sum(minutes) / len(minutes) if minutes else 0.0
        if average < BIG_MINUTES:
            continue
        missed = 0
        for r in reversed(rows):
            if r.played:
                break
            missed += 1
        status, note = health[mate]
        found.append(MissingTeammate(profiles[mate][0], status, note, average, missed))
    return sorted(found, key=lambda m: (-m.minutes, m.name))
