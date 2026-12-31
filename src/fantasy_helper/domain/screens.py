"""LeagueScreen: one league's main screen, as the morning run saves it with the daily report
(ADR 0054).

The cards in a report are sentences. The redesigned app draws the same facts as a graph, bars and
photos, so it needs the numbers themselves. Every one of them is computed by code before the
report is announced (ADR 0004): the app only draws them, and adds up the scores of locked games.

A screen is saved inside its report and read back for as long as the report is. A new field
therefore always has a default, so a screen saved before it existed still opens.
"""

from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from fantasy_helper.domain._base import DomainModel, UtcDatetime
from fantasy_helper.domain.facts import FactAdds, FactMatchup
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.totals import RunningTotals


class ScreenMode(StrEnum):
    """Which of the three layouts the league gets."""

    POINTS = "points"
    CATEGORIES = "categories"
    LOCK_IN = "lock_in"


class ScreenPlayer(DomainModel):
    player_id: UUID
    name: str = Field(min_length=1)


# ----------------------------------------------------------------------- games left


class DayGames(DomainModel):
    """One day still to play. `mine` and `theirs` are the games that fit a starting slot, and the
    bench numbers the games left over once the slots are full. A lock-in league has no such limit:
    its numbers are the games of starters who haven't locked, and nothing is left over."""

    day: date
    mine: int = Field(ge=0)
    my_bench: int = Field(default=0, ge=0)
    theirs: int | None = Field(default=None, ge=0)  # None: no opponent this week
    their_bench: int | None = Field(default=None, ge=0)


class GamesLeft(DomainModel):
    slots: int = Field(ge=0)  # starting slots on any one day
    days: tuple[DayGames, ...] = ()
    mine: int = Field(ge=0)
    theirs: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _totals_are_the_days(self) -> Self:
        if self.mine != sum(d.mine for d in self.days):
            raise ValueError("my games left must be the days' sum")
        known = self.theirs is not None
        if any((d.theirs is not None) != known for d in self.days):
            raise ValueError("the opponent's games are known on every day or on none")
        if self.theirs is not None and self.theirs != sum(d.theirs or 0 for d in self.days):
            raise ValueError("the opponent's games left must be the days' sum")
        return self


# ----------------------------------------------------------------------- moves


class MoveSource(StrEnum):
    CLAUDE = "claude"
    ENGINE = "engine"


class ScreenMove(DomainModel):
    """One add and drop, with the numbers logged in the registry."""

    source: MoveSource
    recommendation_id: UUID
    add: ScreenPlayer
    drop: ScreenPlayer
    gain: float  # expected points this week
    games_added: int  # more games in a starting slot
    add_days: tuple[date, ...] = ()  # the days the added player would start
    ahead: float | None = Field(default=None, ge=0, le=1)  # how often the engine's move pays off
    # Claude's words, each on its own: why, the case against, and "low", "medium" or "high".
    # An engine move has none of them.
    why: str | None = None
    against: str | None = None
    confidence: str | None = None


class SeasonMove(DomainModel):
    """One add and drop for the rest of the season, with the numbers logged in the registry
    (ADR 0061). A categories league has no points to show: `helps` and `costs` name what changes."""

    recommendation_id: UUID
    add: ScreenPlayer
    drop: ScreenPlayer
    gain: float  # a game, in the league's own value
    ahead: float = Field(ge=0, le=1)  # how often a move like it has paid off
    # Points leagues: each player's estimate for the rest of the season and his average so far.
    add_value: float | None = None
    drop_value: float | None = None
    add_average: float | None = None
    drop_average: float | None = None
    add_last: tuple[float, ...] = ()  # the added player's last few games, oldest first
    helps: tuple[str, ...] = ()
    costs: tuple[str, ...] = ()


class SeasonView(DomainModel):
    """Free agents worth more than someone on my team for the rest of the season, whatever this
    week's schedule says, and how many free agents who played this season weren't judged, and
    why."""

    moves: tuple[SeasonMove, ...] = ()
    judged: int = Field(ge=0)
    hurt: int = Field(default=0, ge=0)  # listed out or suspended
    few_games: int = Field(default=0, ge=0)
    idle: int = Field(default=0, ge=0)  # hasn't played lately
    unmatched: int = Field(default=0, ge=0)  # played, but not matched to this league's platform


class PickedPlayer(ScreenPlayer):
    projected: float  # over the pick's days, in the league's own value
    games: int = Field(ge=0)


class PickWhy(DomainModel):
    """One of Claude's reasons, and the facts it points at, as Claude was given them."""

    text: str
    facts: tuple[str, ...] = ()


class AgentPick(DomainModel):
    """Claude's own add of the day beside the numbers' (ADR 0067), as logged in the registry. It
    was made before Claude heard any of the user's takes."""

    recommendation_id: UUID
    pick: PickedPlayer
    numbers: PickedPlayer  # the most projected of the same players; the same one when they agree
    points: bool  # `projected` is fantasy points; otherwise a categories league's score
    day: date
    last: date  # the last day that counts
    confidence: str  # "low", "medium" or "high"
    reasons: tuple[PickWhy, ...]
    against: PickWhy
    offered: int = Field(ge=1)  # how many Claude chose from
    considered: int = Field(ge=1)  # free agents those were taken from
    # Free agents who have played this season and couldn't be offered, and why.
    hurt: int = Field(default=0, ge=0)
    no_games: int = Field(default=0, ge=0)
    unmatched: int = Field(default=0, ge=0)


# ----------------------------------------------------------------------- last night


class Mark(StrEnum):
    """Where a night fell against the player's usual range."""

    ABOVE = "above"
    NORMAL = "normal"
    BELOW = "below"


class PlayerNight(ScreenPlayer):
    """What one player did last night, in the league's own value, against what was expected."""

    nba_team: str | None = None
    owner: str | None = None  # the fantasy team that had him; None: a free agent, or not known
    slot: str | None = None
    started: bool | None = None  # in a starting slot, so his night counted; None: not known
    value: float | None = None  # None: he didn't play
    # What was expected going in. None when there was nothing to go on, or he wasn't expected to
    # play.
    expected: float | None = None
    # His usual range, and its middle: what was expected, and about half his games around it
    # (`engine.recap.USUAL_SPREADS`). For a player who played without being expected to, his typical
    # game. So everyone who played has one, except in a first game nobody projected.
    usual: float | None = None  # missing from screens saved before 2026-12-28: use `expected`
    low: float | None = None
    high: float | None = None
    mark: Mark | None = None  # None: he didn't play, or has no usual range
    line: dict[str, float] = Field(default_factory=dict)  # his box score; a missing stat is 0
    added_by: str | None = None  # recent pickups: who added him, and the day
    added_on: date | None = None

    @model_validator(mode="after")
    def _a_range_is_whole(self) -> Self:
        if (self.low is None) != (self.high is None):
            raise ValueError("a usual range has both ends")
        if self.low is not None and self.expected is None and self.usual is None:
            raise ValueError("a usual range is around what was expected, or his typical game")
        if self.mark is not None and (self.value is None or self.low is None):
            raise ValueError("a mark compares a night with a usual range")
        return self


class LastNight(DomainModel):
    day: date
    games: int = Field(ge=0)  # NBA games that night; 0: nothing below
    opponent: str | None = None
    lineups_known: bool = False  # False: the night's lineups weren't saved, so no team is shown
    # Points leagues: each lineup's total. Lock-in: its games' scores before locks, never a score.
    my_points: float | None = None
    their_points: float | None = None
    mine: tuple[PlayerNight, ...] = ()
    theirs: tuple[PlayerNight, ...] = ()
    # Across the league.
    top: tuple[PlayerNight, ...] = ()
    pickups: tuple[PlayerNight, ...] = ()
    better: tuple[PlayerNight, ...] = ()
    worse: tuple[PlayerNight, ...] = ()
    sat_out: tuple[PlayerNight, ...] = ()

    def players(self) -> Sequence[PlayerNight]:
        return (*self.mine, *self.theirs, *self.top, *self.pickups, *self.better, *self.worse,
                *self.sat_out)  # fmt: skip


# ----------------------------------------------------------------------- roster


class DayStatus(StrEnum):
    STARTS = "starts"
    BENCH = "bench"  # better players fill the slots that day (lock-in: he's on the bench)
    OUT = "out"  # not expected to play
    NO_PROJECTION = "no_projection"  # his team plays, and no provider projects him


class RosterDay(DomainModel):
    day: date
    status: DayStatus


class RosterPlayer(ScreenPlayer):
    """One of my players this week. His last night, if he had a game, is in `LastNight.mine`."""

    nba_team: str | None = None
    slot: str
    days: tuple[RosterDay, ...] = ()  # his team's games left this week, in order
    # Points a game above (or below) the best free agent for his slot. Points leagues only.
    over_replacement: float | None = None


# ----------------------------------------------------------------------- locks


class LockGame(DomainModel):
    game_id: UUID  # what a tap sends to PUT /v1/locks
    day: date
    points: float


class LockAdvice(DomainModel):
    """The lock-or-pass call, as logged."""

    recommendation_id: UUID
    lock: bool  # False: wait
    score: float
    waiting: float  # what waiting is worth
    near_tie: bool
    ahead: float = Field(ge=0, le=1)  # how often the call comes out ahead
    decide_by: UtcDatetime
    claude: str | None = None


class LockStarter(ScreenPlayer):
    """One starter's week. Each game comes with its points, so the score changes the moment a
    lock is tapped, before the next morning's run has seen it."""

    slot: str
    games: tuple[LockGame, ...] = ()  # played this week, in order
    locked_game_id: UUID | None = None  # as known when the report was built
    lockable_game_id: UUID | None = None  # mine only: the game he can still lock
    advice: LockAdvice | None = None  # mine only
    days_left: tuple[date, ...] = ()

    @model_validator(mode="after")
    def _names_its_own_games(self) -> Self:
        ids = {g.game_id for g in self.games}
        for named in (self.locked_game_id, self.lockable_game_id):
            if named is not None and named not in ids:
                raise ValueError("a locked or lockable game must be one of his games")
        return self


class LockBoard(DomainModel):
    mine: tuple[LockStarter, ...]
    theirs: tuple[LockStarter, ...] = ()  # empty: no opponent stored this week


# ----------------------------------------------------------------------- categories


class Standing(StrEnum):
    WINNING = "winning"
    LOSING = "losing"
    TIED = "tied"


class CategoryBar(DomainModel):
    name: str = Field(min_length=1)
    mine: float
    theirs: float
    ratio: bool  # a rate such as FG%, as a fraction
    higher_is_better: bool
    standing: Standing
    # How clear the lead is, for the bar's length and shade: 1 (winning clearly) to -1 (losing
    # clearly), 0 only when tied. Not a chance to win the category.
    lean: float = Field(ge=-1, le=1)

    @model_validator(mode="after")
    def _leans_the_way_it_stands(self) -> Self:
        side = {Standing.WINNING: 1, Standing.LOSING: -1, Standing.TIED: 0}[self.standing]
        if (self.lean > 0) - (self.lean < 0) != side:
            raise ValueError("a bar leans the way the category stands")
        return self


class CategoryBoard(DomainModel):
    week: int
    through: date  # the last day counted
    final: bool  # that day was the matchup's last
    opponent: str
    bars: tuple[CategoryBar, ...]

    def count(self, standing: Standing) -> int:
        return sum(1 for b in self.bars if b.standing is standing)


# ----------------------------------------------------------------------- who may not play


class PointRange(DomainModel):
    """A team's final points, 8 times in 10."""

    low: float
    high: float


class Swing(ScreenPlayer):
    """A player on either team who may miss a game left this week, and what it would change. The
    projection the screen shows counts his unsure games at `chance`."""

    mine: bool
    chance: float = Field(gt=0, lt=1)  # that he plays each one
    games: int = Field(ge=1)  # the games left that aren't sure
    # Points his team's final total gains if he plays them all, over sitting them all out. Someone
    # else takes his slot when he sits, if anyone can. Below 0 in a lock-in week when the game he
    # has already played is better than the one to come.
    gain: float
    counted: float  # how much of `gain` the projection counts now
    win_if_plays: float | None = Field(default=None, ge=0, le=1)  # my chance to win
    win_if_sits: float | None = Field(default=None, ge=0, le=1)


# ----------------------------------------------------------------------- since the morning


class LiveKind(StrEnum):
    """What changed about a player."""

    OUT = "out"  # listed out or suspended
    DAY_TO_DAY = "day_to_day"
    ACTIVE = "active"  # no longer listed
    RULED_OUT = "ruled_out"  # listed out before, and now the NBA's report rules him out of a game
    ADDED = "added"
    DROPPED = "dropped"  # traded away counts too
    STARTED = "started"  # moved from the bench or injured reserve to a starting slot
    BENCHED = "benched"
    RESERVE = "reserve"  # moved to injured reserve


class LiveChange(ScreenPlayer):
    kind: LiveKind
    mine: bool | None = None  # on my team, or my opponent's; None: neither
    at: UtcDatetime  # when the app saw it


class LiveUpdate(DomainModel):
    """The numbers were worked out again after the morning, because of these changes (ADR 0074).
    Last night and Claude's words are still the morning's."""

    at: UtcDatetime
    # The day's, newest first. Empty: news came in, and the morning's numbers already counted it.
    changes: tuple[LiveChange, ...] = ()
    # The games ahead that both teams' players are ruled out of, as counted in these numbers.
    ruled_out: dict[UUID, tuple[date, ...]] = Field(default_factory=dict)
    # Added today after their game had started: these numbers leave that game out.
    joined_late: tuple[UUID, ...] = ()


# ----------------------------------------------------------------------- the screen


class LeagueScreen(DomainModel):
    """Everything one league's screen shows. A part that couldn't be built, or that the league's
    format doesn't have, is None or empty, and the app leaves it out."""

    mode: ScreenMode
    week: int
    week_start: date
    week_end: date
    opponent: str | None = None
    # Points and lock-in leagues: both teams' projected week and my chance to win.
    matchup: FactMatchup | None = None
    odds_call_id: UUID | None = None  # the logged chance to win
    # Which rosters these numbers were worked out from. Another run can store newer ones since.
    rosters_mark: str | None = None
    # The week behind the chance to win was saved, so the app can ask for it again (ADR 0064).
    can_recalculate: bool = False
    my_range: PointRange | None = None  # final points; None without a matchup
    their_range: PointRange | None = None
    swings: tuple[Swing, ...] = ()  # both teams' players who may not play, biggest change first
    totals: RunningTotals | None = None  # the graph; daily-lineup points leagues only
    games_left: GamesLeft | None = None
    adds: FactAdds | None = None
    moves: tuple[ScreenMove, ...] = ()  # Claude's first, then any it left out of the engine's plan
    season: SeasonView | None = None  # None: too early in the season, held, or it broke
    agent: AgentPick | None = None  # Claude's own add of the day; None: switched off, or none made
    night: LastNight | None = None
    roster: tuple[RosterPlayer, ...] = ()
    # Everyone who was listed out, suspended or day to day that morning, on a team or not.
    # Empty on screens saved before 2026-12-31.
    listed: dict[UUID, InjuryStatus] = Field(default_factory=dict)
    locks: LockBoard | None = None  # lock-in leagues only
    categories: CategoryBoard | None = None  # categories leagues only
    warnings: tuple[str, ...] = ()  # one short line each: what to treat with care today
    summary: str | None = None  # Claude's, when it wrote today's report
    recap: str | None = None  # Claude on last night
    live: LiveUpdate | None = None  # None: these are the morning's numbers
