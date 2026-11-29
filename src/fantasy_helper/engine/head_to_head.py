"""Pair two teams' starters by rank: best against best, and so on (lock-in stage 2, ADR 0037).

Pure. Each side is ranked by season average, highest first; a player with no average (too few
games) ranks after everyone who has one. Ties, and that no-average group, go by name, then id, so
the pairs never depend on the order the players came in. The shorter side's missing counterparts
are None. This is a way to line players up for reading, not a forecast and not advice.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class RankedInput:
    player_id: UUID
    name: str
    average: float | None  # his season average in this league's scoring; None: too few games


def rank(players: Sequence[RankedInput]) -> list[RankedInput]:
    """Best average first; no average last; ties by name, then id."""
    return sorted(
        players,
        key=lambda p: (p.average is None, -(p.average or 0.0), p.name, str(p.player_id)),
    )


def pair_by_rank(
    mine: Sequence[RankedInput], theirs: Sequence[RankedInput]
) -> list[tuple[RankedInput | None, RankedInput | None]]:
    """The two sides' players paired in rank order, `None` where one side has run out."""
    a, b = rank(mine), rank(theirs)
    return [
        (a[i] if i < len(a) else None, b[i] if i < len(b) else None)
        for i in range(max(len(a), len(b)))
    ]
