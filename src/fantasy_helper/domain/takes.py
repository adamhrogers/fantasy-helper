"""Your watchlist and takes: beliefs about players, dated and graded over time.

Each take has a direction and a horizon so code can grade it without an LLM (decision D7).
"""

import unicodedata
from datetime import datetime, timedelta
from enum import IntEnum, StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, Field, StringConstraints

from fantasy_helper.domain._base import DomainModel, UtcDatetime, new_id


class Direction(StrEnum):
    BEAT = "beat"  # will outperform projections
    TRAIL = "trail"  # will underperform projections

    @property
    def sign(self) -> int:
        return 1 if self is Direction.BEAT else -1


class Horizon(IntEnum):
    DAYS_7 = 7
    DAYS_14 = 14
    DAYS_30 = 30


Conviction = Annotated[int, Field(ge=1, le=5)]


def _one_line(value: str) -> str:
    # Control characters (a line break, a NUL that Postgres can't store), lone surrogates, and
    # Unicode's own line and paragraph separators. Emoji joiners are fine.
    if any(unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in value):
        raise ValueError("a take is one line of plain text")
    return value


TakeText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=280),
    AfterValidator(_one_line),
]


class WatchlistEntry(DomainModel):
    id: UUID = Field(default_factory=new_id)
    user_id: UUID
    player_id: UUID
    added_at: UtcDatetime
    active: bool = True


class Take(DomainModel):
    """A dated, immutable belief. Editing a take creates a new one that supersedes it."""

    id: UUID = Field(default_factory=new_id)
    user_id: UUID
    player_id: UUID
    created_at: UtcDatetime
    direction: Direction
    horizon: Horizon
    conviction: Conviction
    text: TakeText
    supersedes_id: UUID | None = None

    @property
    def window_end(self) -> datetime:
        return self.created_at + timedelta(days=int(self.horizon))


class SavedTake(DomainModel):
    """A stored take as its owner sees it: who it's about, and the take that replaced it, if any."""

    take: Take
    player_name: str
    superseded_by_id: UUID | None = None
