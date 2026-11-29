"""The FactSheet: the compact, code-computed facts about one league that models read (ADR 0004).

Every number in it comes from the engine. It's stored (append-only, hashed) as the replay unit
for evals and shadow runs, and read with one lookup (ADR 0020). v1 (M2) is the weekly sheet.
"""

import hashlib
import json
from datetime import date
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, computed_field, model_validator

from fantasy_helper.domain._base import DomainModel, UtcDatetime, new_id
from fantasy_helper.domain.totals import RunningTotals

TOKEN_BUDGET = 12_000  # a FactSheet must fit a prompt comfortably (tested)


class SheetKind(StrEnum):
    WEEKLY = "weekly"


class FactPlayer(DomainModel):
    player_id: UUID
    name: str
    nba_team: str | None = None
    slot: str  # roster slot, or "FA"
    games: int  # games left this week
    started: int  # of those, games in a starting slot
    per_game: float  # expected points a game, in this league's scoring
    value_over_replacement: float | None = None


class FactMove(DomainModel):
    add: UUID
    add_name: str
    drop: UUID
    drop_name: str
    gain: float  # expected points added to this week's started lineup
    games_added: int


class LeftOut(StrEnum):
    """Why a player with a game on a day isn't counted in the plan for it."""

    OUT = "out"  # he isn't expected to play (listed out, or the provider has no row for him)
    NO_PROJECTION = "no_projection"  # no provider projects him for that game, so it can't count
    OUTRANKED = "outranked"  # he's in one of my starting slots, but better players fill them


class FactLeftOut(DomainModel):
    name: str
    reason: LeftOut
    in_lineup: bool  # he's in one of my starting slots now (not on the bench)


class FactNoGames(DomainModel):
    """A player on my active roster the schedule has no game for this week: either his team
    really has none, or the team code on file doesn't match the schedule's."""

    name: str
    nba_team: str | None = None


class FactDay(DomainModel):
    day: date
    games: int  # my players expected to play that day
    started: int  # of those, how many fit a starting slot
    slots: int  # starting slots
    left_out: tuple[FactLeftOut, ...] = ()  # who had a game but wasn't counted, and why


class FactAdds(DomainModel):
    """The league's add limit for this matchup week, and how much of it is left."""

    allowed: int = Field(ge=0)
    left: int = Field(ge=0)


class FactMatchup(DomainModel):
    opponent: str
    my_points: float
    my_sd: float
    their_points: float
    their_sd: float
    # Mid-week: points already banked this week (in my_points / their_points too), from our
    # box scores and each finished day's lineup. None for a whole-week projection.
    my_banked: float | None = None
    their_banked: float | None = None
    # None when the score so far is unknown (a missing lineup): a win probability from the rest
    # of the week alone would mislead. A lock-in league's projection is the whole week, so it
    # always has one.
    win_probability: float | None = Field(default=None, ge=0, le=1)
    # Lock-in leagues (ADR 0037): of the opponent's stored starters, how many have played this
    # week with no lock tapped (counted at his last game, with his played games' spread).
    their_untold: int | None = Field(default=None, ge=0)
    their_starters: int | None = Field(default=None, ge=0)


class HeadToHeadStatus(StrEnum):
    """Where one starter's lock stands this week. The two teams are not alike: my untapped player
    who has played is `not_locked` (I would have tapped him), the opponent's is `not_known`."""

    LOCKED = "locked"  # a lock is tapped: his week is settled
    NOT_LOCKED = "not_locked"  # mine only: played, no lock tapped
    NOT_KNOWN = "not_known"  # his only: played, no lock tapped, so nobody knows
    # No game before today this week. Today's game is not counted as played, even if it has
    # started or finished: scores run through the day before the report.
    NOT_PLAYED = "not_played"


class FactPlayedGame(DomainModel):
    day: date | None = None  # None: not known (hand-built data)
    points: float


class FactHeadToHeadPlayer(DomainModel):
    """One starter in the head-to-head view: his season average, his lock state this week, and
    the engine's estimate of the game that counts (the one the win forecast uses)."""

    player_id: UUID
    name: str
    slot: str
    season_average: float | None = None  # rounded to 1; None under 3 games this season
    status: HeadToHeadStatus
    locked_points: float | None = None
    locked_day: date | None = None
    played: tuple[FactPlayedGame, ...] = ()  # games played this week before today, in order
    # Games the engine projects him for, from today on (today's game counts even if it has
    # started), including any he is ruled out of.
    games_left: int = Field(ge=0)
    games_ruled_out: int = Field(default=0, ge=0)  # of those, games with no chance of playing
    games_without_projection: int = Field(default=0, ge=0)  # games left no provider projects
    expected: float  # rounded to 1
    sd: float = Field(ge=0)  # rounded to 1

    @model_validator(mode="after")
    def _ruled_out_are_among_the_games(self) -> Self:
        if self.games_ruled_out > self.games_left:
            raise ValueError("games ruled out are among the games from today on")
        return self

    @model_validator(mode="after")
    def _locked_exactly_when_there_is_a_locked_score(self) -> Self:
        if (self.status is HeadToHeadStatus.LOCKED) != (self.locked_points is not None):
            raise ValueError("a player is locked exactly when he has a locked score")
        if self.locked_day is not None and self.locked_points is None:
            raise ValueError("a locked day needs a locked score")
        return self


class FactHeadToHeadRow(DomainModel):
    rank: int = Field(ge=1)
    mine: FactHeadToHeadPlayer | None = None
    theirs: FactHeadToHeadPlayer | None = None

    @model_validator(mode="after")
    def _sides(self) -> Self:
        if self.mine is None and self.theirs is None:
            raise ValueError("a row needs at least one player")
        if self.mine is not None and self.mine.status is HeadToHeadStatus.NOT_KNOWN:
            raise ValueError("my player is never 'not known': untapped means not locked")
        if self.theirs is not None and self.theirs.status is HeadToHeadStatus.NOT_LOCKED:
            raise ValueError("the opponent's player is never 'not locked': untapped is not known")
        return self


class FactHeadToHead(DomainModel):
    """Both teams' current starters paired by season-average rank (lock-in leagues). Not advice,
    and the rows need not add up to the forecast, which picks each team's best lineup."""

    opponent: str
    rows: tuple[FactHeadToHeadRow, ...]


class FactTotalCheck(DomainModel):
    """One team's points banked this week, counted by us, next to the platform's own total for the
    same days. A check only (ADR 0022): the weekly overview shows it only when they differ."""

    name: str
    mine: bool
    ours: float
    reported: float  # the platform's own number for the same days
    platform: str  # who reported it ("ESPN")


class FactSheet(DomainModel):
    id: UUID = Field(default_factory=new_id)
    league_id: UUID
    kind: SheetKind
    week: int
    from_day: date
    as_of: UtcDatetime
    settings_version: int
    projection_snapshot_ids: tuple[UUID, ...] = ()
    points_league: bool
    games: int
    startable: int
    days: tuple[FactDay, ...] = ()
    without_games: tuple[FactNoGames, ...] = ()
    matchup: FactMatchup | None = None
    # Lock-in leagues with an opponent: both teams' starters paired by rank (stage 2). None
    # otherwise, and in every sheet saved before the field existed (2026-11-29).
    head_to_head: FactHeadToHead | None = None
    adds: FactAdds | None = None  # None: the league doesn't limit adds
    # Points leagues with daily lineups only: both teams' running points over the week, banked so
    # far then projected (the chart). None where the totals aren't real (lock-in, categories,
    # a finished day with no stored lineup).
    running_totals: RunningTotals | None = None
    banked_checks: tuple[FactTotalCheck, ...] = ()  # each team's banked points against ESPN's own
    my_players: tuple[FactPlayer, ...]
    free_agents: tuple[FactPlayer, ...] = ()  # the best few, for context
    moves: tuple[FactMove, ...] = ()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def content_hash(self) -> str:
        """Same facts, same hash, whenever and wherever they were built."""
        payload = self.model_dump(mode="json", exclude={"id", "as_of", "content_hash"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def approx_tokens(self) -> int:
        """About 4 characters a token."""
        return len(self.model_dump_json()) // 4
