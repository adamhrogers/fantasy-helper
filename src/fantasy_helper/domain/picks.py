"""Claude's own add of the day (ADR 0064): what it is asked to choose from, and its answer.

`facts` builds the question, `brain` asks it and checks the answer, and `pipeline` logs the pick.
They can't import each other, so the shapes live here.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from pydantic import Field

from fantasy_helper.domain._base import DomainModel
from fantasy_helper.domain.drafts import Confidence


@dataclass(frozen=True)
class PickFact:
    id: str  # "F12", unique across the sheet
    text: str


@dataclass(frozen=True)
class PickOption:
    """One free agent on offer, with everything Claude is told about him."""

    id: str  # "P4"
    player_id: UUID
    name: str
    projected: float  # over the days ahead, in the league's own value; a game missed is 0
    games: int  # his team's games in those days
    status: str  # his latest injury status, or "active"
    facts: tuple[PickFact, ...]


@dataclass(frozen=True)
class PickLeftOut:
    """Free agents who have played this season and couldn't be offered, and why."""

    hurt: int = 0  # listed out or suspended
    no_games: int = 0  # his team doesn't play in the days ahead
    unmatched: int = 0  # not matched to a player on this platform, so he can't be added


@dataclass(frozen=True)
class PickSheet:
    """One league's question for one morning."""

    day: date  # the morning, in the NBA's time zone
    last: date  # the last day that counts
    points: bool  # fantasy points; otherwise a categories league's score
    options: tuple[PickOption, ...]  # by name, so the order says nothing about the numbers
    considered: int  # free agents the options were chosen from
    left_out: PickLeftOut
    first_tip_utc: datetime  # the next game in those days: the pick is logged before it
    projection_snapshot_ids: tuple[UUID, ...]
    settings_version: int
    news_complete: bool = True  # False: some players' newest notes weren't fetched this morning

    @property
    def numbers_pick(self) -> PickOption:
        """The most projected: what the numbers alone would add. Ties go to the lower id."""
        return min(self.options, key=lambda o: (-o.projected, o.player_id))

    def facts(self) -> Iterator[PickFact]:
        for option in self.options:
            yield from option.facts


class PickReason(DomainModel):
    text: str
    facts: tuple[str, ...] = Field(description="ids of the facts it rests on")


class PickAnswer(DomainModel):
    """Claude's answer. The schema carries no lengths or counts; code checks those."""

    pick: str = Field(description="the player's id, such as P4")
    reasons: tuple[PickReason, ...]
    against: PickReason
    confidence: Confidence


@dataclass(frozen=True)
class CheckedReason:
    text: str
    facts: tuple[str, ...]  # the facts themselves, as Claude was given them


@dataclass(frozen=True)
class CheckedPick:
    option: PickOption
    reasons: tuple[CheckedReason, ...]
    against: CheckedReason
    confidence: Confidence
    loose_numbers: int  # numbers from the sheet, but not from the facts the reason points at


@dataclass(frozen=True)
class PickVerdict:
    checked: CheckedPick | None  # only when there's no problem
    problems: Mapping[str, int]  # by kind: counts, never text
