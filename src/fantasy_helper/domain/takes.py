"""Your watchlist and takes: beliefs about players, dated and graded over time.

A take is the user's own words, and how long it holds. It may also say which way it points, so code
can grade it without an LLM (decision D7), and how sure the user is.
"""

import unicodedata
from datetime import datetime, timedelta
from enum import IntEnum, StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from fantasy_helper.domain._base import DomainModel, UtcDatetime, new_id


class Direction(StrEnum):
    """Against what the app expects of him from here on (`facts.player_numbers`)."""

    BEAT = "beat"
    TRAIL = "trail"

    @property
    def sign(self) -> int:
        return 1 if self is Direction.BEAT else -1


class Horizon(IntEnum):
    """A take that holds for some days. One for the rest of the season names the season instead."""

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


TAKE_TEXT_MAX = 1000  # characters: room to say it in your own words

TakeText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=TAKE_TEXT_MAX),
    AfterValidator(_one_line),
]


class WatchlistEntry(DomainModel):
    id: UUID = Field(default_factory=new_id)
    user_id: UUID
    player_id: UUID
    added_at: UtcDatetime
    active: bool = True


class Take(DomainModel):
    """A dated, immutable belief. Editing a take creates a new one that supersedes it. It holds
    for `horizon` days, or for the rest of `season`: always exactly one of the two. One without a
    `direction` can be read, but not graded as right or wrong."""

    id: UUID = Field(default_factory=new_id)
    user_id: UUID
    player_id: UUID
    created_at: UtcDatetime
    direction: Direction | None = None
    horizon: Horizon | None
    season: int | None = None
    conviction: Conviction | None = None
    text: TakeText
    supersedes_id: UUID | None = None

    @model_validator(mode="after")
    def _one_length(self) -> Self:
        if (self.horizon is None) == (self.season is None):
            raise ValueError("a take holds for some days or for the rest of a season")
        return self


class SavedTake(DomainModel):
    """A stored take as its owner sees it: who it's about, and the take that replaced it, if any."""

    take: Take
    player_name: str
    espn_id: str | None = None  # for his photo
    season_last_tip: UtcDatetime | None = None  # a season take's last game, as scheduled now
    superseded_by_id: UUID | None = None

    @property
    def window_end(self) -> datetime | None:
        """When the take is up. None only if its season's schedule isn't loaded."""
        if self.take.horizon is None:
            return self.season_last_tip
        return self.take.created_at + timedelta(days=int(self.take.horizon))
