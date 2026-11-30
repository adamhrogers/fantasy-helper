"""The FactSheet: the compact, code-computed facts about one league that models read (ADR 0004).

Every number in it comes from the engine. It's stored (append-only, hashed) as the replay unit
for evals and shadow runs, and read with one lookup (ADR 0020). v1 (M2) is the weekly sheet;
the daily sheet (M4 A5, ADR 0042) adds last night's recap, the lock calls and scored moves.
"""

import hashlib
import json
import math
from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from itertools import combinations
from typing import Self
from uuid import UUID

from pydantic import Field, JsonValue, computed_field, model_validator

from fantasy_helper.domain._base import DomainModel, UtcDatetime, new_id
from fantasy_helper.domain.recommendations import Action
from fantasy_helper.domain.totals import RunningTotals

TOKEN_BUDGET = 12_000  # a FactSheet must fit a prompt comfortably (tested)


class SheetKind(StrEnum):
    WEEKLY = "weekly"
    DAILY = "daily"


def _content_hash(sheet: DomainModel) -> str:
    """Sorted compact JSON of everything but `id`, `as_of` and the hash itself, then sha256. The
    weekly sheet's hashes depend on this exact logic (pinned in a test)."""
    payload = sheet.model_dump(mode="json", exclude={"id", "as_of", "content_hash"})
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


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
        return _content_hash(self)

    def approx_tokens(self) -> int:
        """About 4 characters a token."""
        return len(self.model_dump_json()) // 4


# --------------------------------------------------------------------------- the daily sheet


class FactRecapPlayer(DomainModel):
    """One player's night, with the recap cards' values and rounding (2 decimals)."""

    player_id: UUID
    name: str
    nba_team: str | None = None
    value: float  # in league points, or a categories index (standard deviations)
    played: bool
    expected: float | None = None  # None: nothing to compare with, or not expected to play
    z: float | None = None  # how many of his own spreads off what was expected
    owner: str | None = None  # "yours", a team's name or "free agent"; None: lineups not known
    slot: str | None = None
    line: dict[str, float] = Field(default_factory=dict)


class FactRecapPickup(DomainModel):
    player: FactRecapPlayer
    added_by: str
    added_on: date
    kind: str  # "free_agent" or "waiver"


class FactRecapSide(DomainModel):
    name: str
    day_points: float | None = None  # None: not known (a lineup wasn't saved)
    week_points: float | None = None
    # Lock-in leagues only: the platform's own score for the week. Never in place of ours.
    platform_week_points: float | None = None


class FactCategoryStanding(DomainModel):
    leading: tuple[str, ...] = ()
    trailing: tuple[str, ...] = ()
    tied: tuple[str, ...] = ()


class FactTotalsDifference(DomainModel):
    """One of our totals that disagrees with the platform's own (shown only when they differ)."""

    side: str  # "me" or "them"
    what: str  # "day", "week" or a category's name
    ours: float
    theirs: float


class FactRecapMatchup(DomainModel):
    mode: str  # "points", "categories" or "lock_in"
    week: int
    final: bool
    opponent: str
    me: FactRecapSide
    them: FactRecapSide
    # Lock-in leagues: last night's day points are game scores before locks, not a total.
    day_points_are: str
    platform: str | None = None  # whose `platform_week_points` they are (lock-in leagues)
    categories: FactCategoryStanding | None = None  # categories leagues; None: totals unknown
    differences: tuple[FactTotalsDifference, ...] = ()


class FactRecap(DomainModel):
    game_day: date
    week: int  # last night's matchup week, which can differ from today's
    games: int  # NBA games last night
    lineup_known: bool
    unit: str  # "points" or "category index"
    good_line: float | None = None  # a good game reaches this; None: too few games yet
    my_starters: tuple[FactRecapPlayer, ...] = ()  # empty when lineups aren't known
    my_bench: tuple[FactRecapPlayer, ...] = ()  # bench players who played
    standouts: tuple[FactRecapPlayer, ...] = ()
    beat: tuple[FactRecapPlayer, ...] = ()  # better than expected, league-wide
    missed: tuple[FactRecapPlayer, ...] = ()  # worse than expected, rostered players
    expected_but_sat: tuple[FactRecapPlayer, ...] = ()
    pickups: tuple[FactRecapPickup, ...] = ()
    matchup: FactRecapMatchup | None = None


class FactUpcomingGame(DomainModel):
    day: date
    mean: float
    sd: float
    play_probability: float


class FactLockChoice(DomainModel):
    """One logged lock-or-pass call, as logged (a rerun never recomputes it)."""

    dedupe_key: str
    player_id: UUID
    player: str
    action: Action
    baseline_action: Action
    score: float
    value_of_waiting: float
    margin: float
    near_tie: bool
    confidence: float
    expected_value: float
    games_left: int
    deadline: UtcDatetime
    upcoming: tuple[FactUpcomingGame, ...] = ()


class MoveStatus(StrEnum):
    """Why a daily sheet has moves or not: the first that applies, in this order."""

    LOCK_IN = "lock_in"
    CATEGORIES = "categories"
    NO_ADD_LIMIT = "no_add_limit"  # no limit means no moves, as in the weekly plan
    NO_ADDS_LEFT = "no_adds_left"
    NONE_FOUND = "none_found"  # no move adds enough (or no free agents, or everyone kept)
    SCORED = "scored"


class FactScoredMove(DomainModel):
    id: str = Field(min_length=1)
    add: UUID
    add_name: str
    drop: UUID
    drop_name: str
    gain: float  # unrounded: this move alone, against no moves
    games_added: int


class FactMoveSet(DomainModel):
    move_ids: tuple[str, ...]  # sorted
    points: float  # unrounded: the week's expected started points with these moves made


class FactMovePlayerGame(DomainModel):
    day: date
    expected: float


class FactMovePlayer(DomainModel):
    player_id: UUID
    name: str
    nba_team: str | None = None
    slot: str  # roster slot, or "FA"
    positions: tuple[str, ...] = ()
    per_game: float  # expected points a game
    games: tuple[FactMovePlayerGame, ...] = ()  # games left this week


class MoveChoiceError(ValueError):
    """A choice of moves the sheet can't price: an unknown or repeated move, a set it doesn't
    hold (too many adds, or two moves sharing a player), or a step below the minimum gain."""


def allowed_move_sets(moves: Sequence[FactScoredMove], adds_left: int) -> set[tuple[str, ...]]:
    """Every non-empty set of at most `adds_left` moves with no shared add or drop."""
    out: set[tuple[str, ...]] = set()
    for size in range(1, min(adds_left, len(moves)) + 1):
        for combo in combinations(moves, size):
            if len({m.add for m in combo}) == size and len({m.drop for m in combo}) == size:
                out.add(tuple(sorted(m.id for m in combo)))
    return out


_NOT_FOR_WRITER = {
    "id", "league_id", "as_of", "content_hash", "settings_version", "projection_snapshot_ids",
    "move_sets", "no_move_points",
}  # fmt: skip


class DailyFactSheet(DomainModel):
    """One league's facts for one report date (M4 A5, ADR 0042). Saved append-only and hashed;
    the date is part of the hash. A separate class from `FactSheet`, whose hashes must not move."""

    id: UUID = Field(default_factory=new_id)
    league_id: UUID
    kind: SheetKind = SheetKind.DAILY
    for_date: date  # the report's date (Eastern)
    week: int  # today's matchup week
    as_of: UtcDatetime
    settings_version: int
    projection_snapshot_ids: tuple[UUID, ...] = ()
    points_league: bool
    lock_in: bool
    first_tip_utc: UtcDatetime | None = None  # None in lock-in leagues: each call has its own
    recap: FactRecap | None = None  # None: last night's data isn't loaded yet
    lock_choices: tuple[FactLockChoice, ...] = ()
    adds: FactAdds | None = None  # None: no limit, or not known
    move_status: MoveStatus
    min_gain: float
    no_move_points: float | None = None
    moves: tuple[FactScoredMove, ...] = ()
    move_sets: tuple[FactMoveSet, ...] = ()
    engine_plan: tuple[FactMove, ...] = ()  # the greedy plan, rounded as the weekly sheet rounds
    move_players: tuple[FactMovePlayer, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.kind is not SheetKind.DAILY:
            raise ValueError("a daily sheet's kind is daily")
        if not math.isfinite(self.min_gain):
            raise ValueError("the minimum gain must be finite")
        ids = [m.id for m in self.moves]
        if len(set(ids)) != len(ids):
            raise ValueError("move ids must be unique")
        if (self.move_status is MoveStatus.SCORED) != bool(self.moves):
            raise ValueError("a sheet is 'scored' exactly when it has moves")
        if not self.moves:
            if self.move_sets or self.no_move_points is not None:
                raise ValueError("without moves there are no sets and no no-move total")
            return self
        if self.adds is None:
            raise ValueError("moves need the league's add limit")
        if self.no_move_points is None or not math.isfinite(self.no_move_points):
            raise ValueError("moves need a finite no-move total")
        keys = [s.move_ids for s in self.move_sets]
        if any(tuple(sorted(k)) != k for k in keys) or len(set(keys)) != len(keys):
            raise ValueError("each move set is listed once, with its ids sorted")
        if set(keys) != allowed_move_sets(self.moves, self.adds.left):
            raise ValueError("the move sets must be exactly the ones the adds left allow")
        if not all(math.isfinite(s.points) for s in self.move_sets):
            raise ValueError("every set's total must be finite")
        totals = {s.move_ids: s.points for s in self.move_sets}
        for m in self.moves:
            if not math.isfinite(m.gain):
                raise ValueError("every gain must be finite")
            if not math.isclose(m.gain, totals[(m.id,)] - self.no_move_points, abs_tol=1e-9):
                raise ValueError(f"move {m.id}'s gain must be its total minus the no-move total")
            if m.gain < self.min_gain:
                raise ValueError(f"move {m.id} gains less than the minimum")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def content_hash(self) -> str:
        """Same facts, same hash, whenever and wherever they were built."""
        return _content_hash(self)

    def step_gains(self, move_ids: Sequence[str]) -> tuple[float, ...]:
        """The unrounded gain of each move in the order given, each the difference between two
        stored totals (the first from the no-move total). Raises `MoveChoiceError` for an unknown
        or repeated move, a set the sheet doesn't hold, or any step below `min_gain`."""
        if not move_ids:
            return ()
        known = {m.id for m in self.moves}
        for i, mid in enumerate(move_ids):
            if mid not in known:
                raise MoveChoiceError(f"unknown move {mid!r}")
            if mid in move_ids[:i]:
                raise MoveChoiceError(f"move {mid!r} is chosen twice")
        assert self.no_move_points is not None  # noqa: S101 (moves exist: validated)
        totals = {s.move_ids: s.points for s in self.move_sets}
        gains: list[float] = []
        before = self.no_move_points
        for i in range(1, len(move_ids) + 1):
            key = tuple(sorted(move_ids[:i]))
            if key not in totals:
                raise MoveChoiceError(
                    f"moves {', '.join(key)} can't all be made: they share a player or need "
                    "more adds than are left"
                )
            gain = totals[key] - before
            if gain < self.min_gain:
                raise MoveChoiceError(
                    f"move {move_ids[i - 1]!r} adds less than {self.min_gain:g} expected points "
                    f"after {', '.join(move_ids[: i - 1])}"
                )
            gains.append(gain)
            before = totals[key]
        return tuple(gains)

    def writer_view(self) -> dict[str, JsonValue]:
        """The part meant for the writer: no ids, times, snapshot ids, set table or no-move total,
        and gains rounded to 1 decimal for display."""
        view: dict[str, JsonValue] = self.model_dump(mode="json", exclude=_NOT_FOR_WRITER)
        view["moves"] = [m.model_dump(mode="json") | {"gain": round(m.gain, 1)} for m in self.moves]
        return view

    def approx_tokens(self) -> int:
        """The writer view's size, at about 4 characters a token (compact JSON)."""
        return len(json.dumps(self.writer_view(), separators=(",", ":"))) // 4

    def saved_bytes(self) -> int:
        """The whole sheet's size as saved JSON."""
        return len(self.model_dump_json().encode())
