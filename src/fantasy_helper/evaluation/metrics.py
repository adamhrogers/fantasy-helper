"""Scoring the engine's saved calls (ADR 0041). Pure functions: no database, no clock.

`grade_call` gives one headline call a lift result and a confidence result, each scored, waiting
or can't be graded with exactly one reason. `summarize` turns the graded calls into the numbers
the command prints. Everything a result needs comes in through `SavedCall` (what was saved) and
`CallContext` (what the grader loaded for that one call), so every rule here can be tested with
hand-built inputs.
"""

import math
import random
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID

from fantasy_helper.domain.calendar import NBA_TIMEZONE, MatchupCalendar
from fantasy_helper.domain.recommendations import (
    AI_KEY_PREFIX,
    MIN_GRADED_CALLS,
    CallOutcome,
    CallType,
)
from fantasy_helper.engine.distributions import GameDistribution
from fantasy_helper.engine.lock_in import continuation_values, value_of_waiting

ENGINE_AGENT_SETUP = "engine"
"""The saved `producer.agent_setup` of the engine's own calls. The pipeline's `ENGINE_PRODUCER`
sits in a layer above this one, so a test checks that the two never differ."""

GRADED_TYPES = (CallType.LOCK_OR_PASS, CallType.STREAM, CallType.MATCHUP_ODDS)

EPSILON = 1e-9  # two totals this close are equal; an average this close to 0 is 0
REPLAY_TOLERANCE = 0.05  # the saved value of waiting is rounded; a bigger gap means a mismatch
SECOND_RESULT_AFTER = timedelta(hours=48)
FINAL_WAIT = timedelta(days=7)  # how long after its week a Sleeper final may still be saved
MIN_LEAGUE_WEEKS = 5
RESAMPLES = 10_000
BUCKET_EDGES = (0.2, 0.4, 0.6, 0.8)
COIN_FLIP_BRIER = 0.25


class Status(StrEnum):
    SCORED = "scored"
    WAITING = "waiting"
    CANT_GRADE = "can't be graded"


class Reason(StrEnum):
    UNREADABLE = "unreadable call"
    NO_LINEUPS = "no saved lineups"
    NO_BASELINE = "no baseline"
    REPLAY_MISMATCH = "replay mismatch"
    MISSING_RULES = "missing rules"
    NOT_POINTS = "not a points league"
    MISSING_PLAYER = "missing player"
    NO_CURRENT_GAME = "no current game score"
    SCHEDULE_CHANGED = "schedule changed"
    MISSING_BOX = "missing box score"
    NOT_ESPN = "not ESPN"
    NO_MATCHUP = "no matchup found"  # none, more than one, or only one team
    NO_WINNER = "no official winner yet"
    WRONG_PERIODS = "wrong scoring periods"
    TIE = "tie"
    NO_FINAL = "no saved final"  # Sleeper's, from the standings (ADR 0069)
    WINDOW_OPEN = "window still open"


# ------------------------------------------------------------------------------- inputs


@dataclass(frozen=True)
class SavedCall:
    """One saved call as the registry holds it, with its JSON fields left unread: a field that
    can't be read must only fail the results that need it."""

    id: UUID
    league_id: UUID
    call_type: str
    key: str
    created_at: datetime
    window_end: datetime
    confidence: float
    claim: Any
    baseline_call: Any
    inputs: Any
    detail: Any


@dataclass(frozen=True)
class Box:
    """One box score row, already scored by the call's own rules version. A game the player sat
    out is a row with `played` false and 0 points."""

    game_id: UUID
    day: date  # Eastern date of the tip
    played: bool
    points: float


@dataclass(frozen=True)
class Matchup:
    """The user's matchup for the saved week, as the database holds it."""

    has_opponent: bool
    winner: str | None  # "home", "away" or "tie" (anything else is unreadable); None = undecided
    my_side: str  # "home" or "away"
    my_periods: tuple[str, ...]  # keys of `points_by_period`, as saved
    their_periods: tuple[str, ...]
    from_standings: bool = False  # Sleeper: the winner is the higher saved final, no periods


@dataclass(frozen=True)
class CallContext:
    """What the grader loaded for one call. Missing data is absent here, never a guess."""

    rules_found: bool = False
    points_league: bool = True  # only read when the rules were found
    existing_players: frozenset[UUID] = frozenset()
    boxes: Mapping[UUID, Sequence[Box]] = field(default_factory=dict)  # every row, each player
    is_espn: bool = False
    matchup: Matchup | None = None
    calendar: MatchupCalendar | None = None  # the platform's matchup weeks


# ------------------------------------------------------------------------------ results


@dataclass(frozen=True)
class Result:
    """One result of one call. `value` is the lift, or `y` for a confidence result. `engine` and
    `other` are the real points behind it: for lift the engine's and the baseline's choice; for
    lock-or-pass confidence the current game and the replay's waiting score; for streaming
    confidence the engine's and no move's differing player-days."""

    status: Status
    reason: Reason | None = None
    value: float | None = None
    engine: float | None = None
    other: float | None = None


@dataclass(frozen=True)
class CallGrade:
    call: SavedCall
    week: int | None
    closed: bool
    differ: bool | None  # None: the two choices aren't both known
    engine_moves: tuple[tuple[str, UUID], ...]
    baseline_moves: tuple[tuple[str, UUID], ...]
    lift: Result
    confidence: Result
    lift_all: Result  # the same, with each missing row counted as a sat-out game
    confidence_all: Result

    def __post_init__(self) -> None:
        # A scored result always belongs to a league-week: the week is never made up.
        results = (self.lift, self.confidence, self.lift_all, self.confidence_all)
        if self.week is None and any(r.status is Status.SCORED for r in results):
            raise ValueError("a scored result needs a saved week")

    @property
    def league_week(self) -> tuple[str, int]:
        if self.week is None:
            raise ValueError("a call without a saved week has no league-week")
        return (str(self.call.league_id), self.week)


class _CantError(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason.value)
        self.reason = reason


class _WaitError(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason.value)
        self.reason = reason


def _cant(reason: Reason) -> Result:
    return Result(Status.CANT_GRADE, reason)


def _scored(value: float, engine: float | None = None, other: float | None = None) -> Result:
    return Result(Status.SCORED, None, value, engine, other)


# ------------------------------------------------------------------------------ reading


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)  # a huge saved integer overflows here
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _uuid(value: object) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _moves(claim: object) -> tuple[tuple[str, UUID], ...] | None:
    if not isinstance(claim, dict):
        return None
    raw = claim.get("moves")
    if not isinstance(raw, list):
        return None
    out: list[tuple[str, UUID]] = []
    for move in raw:
        if not isinstance(move, dict):
            return None
        pid = _uuid(move.get("player_id"))
        action = move.get("action")
        if pid is None or not isinstance(action, str):
            return None
        out.append((action, pid))
    return tuple(out)


def claim_moves(claim: object) -> tuple[tuple[str, UUID], ...]:
    """A saved claim's (action, player) moves; none when they can't be read."""
    return _moves(claim) or ()


def _first_action(claim: object) -> str | None:
    """The first move's action alone: a choice needs nothing else, so a missing or bad player
    ID, or a bad later move, never makes it unreadable."""
    if not isinstance(claim, dict):
        return None
    raw = claim.get("moves")
    if not isinstance(raw, list) or not raw or not isinstance(raw[0], dict):
        return None
    action = raw[0].get("action")
    return action if action in ("lock", "pass") else None


def first_action(claim: object) -> str | None:
    """`_first_action`, for the call list."""
    return _first_action(claim)


def settings_version_of(call: SavedCall) -> int | None:
    inputs = call.inputs
    version = _whole(inputs.get("settings_version")) if isinstance(inputs, dict) else None
    return version if version is not None and version >= 1 else None


def saved_week(call: SavedCall) -> int | None:
    detail = call.detail
    week = _whole(detail.get("week")) if isinstance(detail, dict) else None
    return week if week is not None and week >= 1 else None


_KEY_WEEK = re.compile(r"[1-9][0-9]*", re.ASCII)  # 1 or higher, digits 0-9, no leading zero


def _key_week(text: str) -> int | None:
    return int(text) if _KEY_WEEK.fullmatch(text) else None


def ai_setup_of_key(key: str) -> str | None:
    """The AI setup an `ai:` key names (ADR 0046), whether or not the rest can be read; None
    for any other key."""
    pieces = key.split(":")
    return pieces[1] if len(pieces) >= 2 and pieces[0] == AI_KEY_PREFIX else None


def _engine_pieces(key: str) -> list[str] | None:
    """The engine key's parts. An AI key is `ai:{setup}:{date}:{engine key}`: its setup must be
    non-empty and its date a real date written as YYYY-MM-DD, or none of it can be read."""
    pieces = key.split(":")
    if pieces[0] != AI_KEY_PREFIX:
        return pieces
    if len(pieces) < 4 or not pieces[1]:
        return None
    day = _day(pieces[2])
    if day is None or day.isoformat() != pieces[2]:
        return None
    return pieces[3:]


def _key_parts(call: SavedCall, prefix: str, parts: int) -> list[str] | None:
    pieces = _engine_pieces(call.key)
    if pieces is None:
        return None
    return pieces if len(pieces) == parts and pieces[0] == prefix else None


def _lock_key(call: SavedCall) -> tuple[UUID, UUID] | None:
    pieces = _key_parts(call, "lock_or_pass", 3)
    if pieces is None:
        return None
    player, game = _uuid(pieces[1]), _uuid(pieces[2])
    return (player, game) if player is not None and game is not None else None


def _stream_key(call: SavedCall) -> tuple[int, UUID, UUID] | None:
    pieces = _key_parts(call, "stream", 4)
    if pieces is None:
        return None
    add, drop = _uuid(pieces[2]), _uuid(pieces[3])
    week = _key_week(pieces[1])
    return (week, add, drop) if week is not None and add and drop else None


def _odds_key_week(call: SavedCall) -> int | None:
    pieces = _key_parts(call, "matchup_odds", 3)
    week = None if pieces is None else _key_week(pieces[1])
    if pieces is None or week is None:
        return None
    day = _day(pieces[2])
    if day is None or day.isoformat() != pieces[2]:  # a real date written as YYYY-MM-DD
        return None
    return week


Lineup = frozenset[tuple[UUID, date]]


def _lineup(raw: object) -> Lineup | None:
    """A saved lineup as player-days; None when it can't be read."""
    if not isinstance(raw, dict):
        return None
    days: set[tuple[UUID, date]] = set()
    for pid_text, dates in raw.items():
        pid = _uuid(pid_text)
        if pid is None or not isinstance(dates, list):
            return None
        for text in dates:
            parsed = _day(text)
            if parsed is None:
                return None
            days.add((pid, parsed))
    return frozenset(days)


def _lineups_raw(call: SavedCall) -> object:
    """The saved `lineups` value, or the marker `_ABSENT` when the call was saved without it."""
    detail = call.detail
    if not isinstance(detail, dict) or "lineups" not in detail:
        return _ABSENT
    return detail["lineups"]


_ABSENT = object()


def referenced_players(call: SavedCall) -> frozenset[UUID]:
    """The player IDs a call's results may need box scores for (best effort: a call that can't
    be read names none)."""
    if call.call_type == CallType.LOCK_OR_PASS.value:
        key = _lock_key(call)
        return frozenset({key[0]}) if key else frozenset()
    if call.call_type == CallType.STREAM.value:
        raw = _lineups_raw(call)
        found: set[UUID] = set()
        if isinstance(raw, dict):
            for name in ("no_move", "engine", "baseline"):
                lineup = _lineup(raw.get(name))
                if lineup:
                    found.update(pid for pid, _ in lineup)
        return frozenset(found)
    return frozenset()


# --------------------------------------------------------------------------- the checks


def _window_closed(call: SavedCall, now: datetime) -> bool:
    return now >= call.window_end


def _second_applies(call: SavedCall, now: datetime) -> bool:
    return now >= call.window_end + SECOND_RESULT_AFTER


def _check_rules_and_player(ctx: CallContext, players: set[UUID]) -> None:
    if not ctx.rules_found:
        raise _CantError(Reason.MISSING_RULES)
    if not ctx.points_league:
        raise _CantError(Reason.NOT_POINTS)
    if any(pid not in ctx.existing_players for pid in players):
        raise _CantError(Reason.MISSING_PLAYER)


def _day_score(ctx: CallContext, player: UUID, day: date) -> tuple[bool, float] | None:
    """(played, points) for a player's rows on one date: the total of the rows he played, and he
    sat out only if he played in none. None when the date has no rows. Row order never matters."""
    rows = [b for b in ctx.boxes.get(player, ()) if b.day == day]
    if not rows:
        return None
    played = [b.points for b in rows if b.played]
    return bool(played), math.fsum(played)


# ---- lock or pass


@dataclass(frozen=True)
class _Forecast:
    day: date
    tip: datetime
    dist: GameDistribution


@dataclass(frozen=True)
class _LockInput:
    player: UUID
    game: UUID
    latest_day: date
    saved_wait: float
    forecasts: tuple[_Forecast, ...]
    week_last_day: date


def _read_lock(call: SavedCall) -> _LockInput:
    key = _lock_key(call)
    detail = call.detail
    if key is None or not isinstance(detail, dict) or settings_version_of(call) is None:
        raise _CantError(Reason.UNREADABLE)
    latest = _day(detail.get("latest_game_date"))
    saved_wait = _number(detail.get("value_of_waiting"))
    upcoming = detail.get("upcoming")
    if latest is None or saved_wait is None or not isinstance(upcoming, list) or not upcoming:
        raise _CantError(Reason.UNREADABLE)
    forecasts: list[_Forecast] = []
    for item in upcoming:
        if not isinstance(item, dict):
            raise _CantError(Reason.UNREADABLE)
        day, tip = _day(item.get("date")), _moment(item.get("tip_utc"))
        mean, sd = _number(item.get("mean")), _number(item.get("sd"))
        play = _number(item.get("play_probability"))
        if (
            day is None or tip is None or mean is None or sd is None or play is None
            or sd < 0 or not 0 <= play <= 1
        ):  # fmt: skip
            raise _CantError(Reason.UNREADABLE)
        forecasts.append(_Forecast(day, tip, GameDistribution(mean, sd, play)))
    if len({f.day for f in forecasts}) < len(forecasts):
        raise _CantError(Reason.UNREADABLE)  # two games on one date can't be told apart
    forecasts.sort(key=lambda f: f.tip)
    # The window ends 08:00 Eastern the day after the week's last day.
    week_last = call.window_end.astimezone(NBA_TIMEZONE).date() - timedelta(days=1)
    return _LockInput(key[0], key[1], latest, saved_wait, tuple(forecasts), week_last)


@dataclass(frozen=True)
class _Replay:
    current: float  # the current game's points
    waiting: float  # what one replay of waiting scored


def _replay(call: SavedCall, ctx: CallContext, missing_as_zero: bool) -> _Replay:
    """The lock checks in the ADR's order, then one replay of the engine's waiting rule."""
    data = _read_lock(call)  # 0. unreadable
    games = [f.dist for f in data.forecasts]
    if abs(value_of_waiting(games) - data.saved_wait) > REPLAY_TOLERANCE:
        raise _CantError(Reason.REPLAY_MISMATCH)  # 1
    _check_rules_and_player(ctx, {data.player})  # 2, 3
    rows = ctx.boxes.get(data.player, ())
    current = next((b for b in rows if b.game_id == data.game and b.played), None)  # by game ID
    if current is None:
        raise _CantError(Reason.NO_CURRENT_GAME)  # 4
    upcoming_days = {f.day for f in data.forecasts}
    if current.day != data.latest_day:
        raise _CantError(Reason.SCHEDULE_CHANGED)  # 5: the current game moved
    for seen in rows:
        if data.latest_day < seen.day <= data.week_last_day and seen.day not in upcoming_days:
            raise _CantError(Reason.SCHEDULE_CHANGED)  # 5: a box score on an unlisted date
    values = continuation_values(games)
    last = len(data.forecasts) - 1
    waiting = 0.0
    for k, forecast in enumerate(data.forecasts):
        score = _day_score(ctx, data.player, forecast.day)
        if score is None and not missing_as_zero:
            raise _CantError(Reason.MISSING_BOX)  # 6
        if score is None or not score[0]:  # sat out: it can't be locked
            if k == last:
                waiting = 0.0
            continue
        # The engine's own lock rule, exactly: no tolerance here.
        if k == last or score[1] >= values[k + 1]:
            waiting = score[1]
            break
    return _Replay(current.points, waiting)


def _grade_lock(
    call: SavedCall, ctx: CallContext, now: datetime, missing_as_zero: bool
) -> tuple[Result, Result]:
    claim = _first_action(call.claim)
    base = _first_action(call.baseline_call)
    replay: _Replay | _CantError | None = None

    def get_replay() -> _Replay:
        nonlocal replay
        if replay is None:
            try:
                replay = _replay(call, ctx, missing_as_zero)
            except _CantError as exc:
                replay = exc
        if isinstance(replay, _CantError):
            raise replay
        return replay

    def lift() -> Result:
        if claim is None or base is None:
            raise _CantError(Reason.UNREADABLE)
        if claim == base:
            return _scored(0.0)
        r = get_replay()
        pts = {"lock": r.current, "pass": r.waiting}
        outcome = CallOutcome(
            recommendation_id=call.id, graded_at=now, followed=None,
            metric_value=pts[claim], baseline_value=pts[base],
        )  # fmt: skip
        return _scored(outcome.lift, pts[claim], pts[base])

    def confidence() -> Result:
        if claim is None:
            raise _CantError(Reason.UNREADABLE)
        r = get_replay()
        if claim == "lock":
            happened = r.waiting <= r.current + EPSILON
        else:
            happened = r.waiting > r.current + EPSILON
        return _scored(1.0 if happened else 0.0, r.current, r.waiting)

    return _run(lift), _run(confidence)


def _run(compute: Any) -> Result:
    try:
        result: Result = compute()
    except _CantError as exc:
        return _cant(exc.reason)
    except _WaitError as exc:
        return Result(Status.WAITING, exc.reason)
    return result


# ---- streaming


def _stream_lineup(call: SavedCall, name: str, *, nullable: bool = False) -> Lineup | None:
    """One saved lineup. Raises when the call was saved without `lineups` (its reason is always
    that) or when the lineup can't be read; returns None only for a null baseline."""
    raw = _lineups_raw(call)
    if raw is _ABSENT:
        raise _CantError(Reason.NO_LINEUPS)
    if not isinstance(raw, dict) or name not in raw:
        raise _CantError(Reason.UNREADABLE)
    if raw[name] is None and nullable:
        return None
    lineup = _lineup(raw[name])
    if lineup is None:
        raise _CantError(Reason.UNREADABLE)
    return lineup


def _compare(
    call: SavedCall,
    ctx: CallContext,
    mine: Lineup,
    other: Lineup,
    missing_as_zero: bool,
) -> tuple[float, float]:
    """Points of the player-days only `mine` starts, and of those only `other` starts. Shared
    player-days cancel out, so they need no rows, rules or players."""
    mine_only, other_only = mine - other, other - mine
    if settings_version_of(call) is None:
        raise _CantError(Reason.UNREADABLE)
    _check_rules_and_player(ctx, {pid for pid, _ in mine_only | other_only})

    def total(days: frozenset[tuple[UUID, date]]) -> float:
        sums = 0.0
        for pid, day in sorted(days, key=lambda d: (str(d[0]), d[1])):
            score = _day_score(ctx, pid, day)
            if score is None:
                if not missing_as_zero:
                    raise _CantError(Reason.MISSING_BOX)
                continue
            sums += score[1]
        return sums

    return total(mine_only), total(other_only)


def _grade_stream(
    call: SavedCall, ctx: CallContext, now: datetime, missing_as_zero: bool
) -> tuple[Result, Result]:
    def lift() -> Result:
        engine = _stream_lineup(call, "engine")
        baseline = _stream_lineup(call, "baseline", nullable=True)
        assert engine is not None  # noqa: S101 (only a baseline can be null)
        if baseline is None:
            raise _CantError(Reason.NO_BASELINE)
        if engine == baseline:
            return _scored(0.0)
        mine, theirs = _compare(call, ctx, engine, baseline, missing_as_zero)
        outcome = CallOutcome(
            recommendation_id=call.id, graded_at=now, followed=None,
            metric_value=mine, baseline_value=theirs,
        )  # fmt: skip
        return _scored(outcome.lift, mine, theirs)

    def confidence() -> Result:
        engine = _stream_lineup(call, "engine")
        no_move = _stream_lineup(call, "no_move")
        assert engine is not None  # noqa: S101
        assert no_move is not None  # noqa: S101
        if engine == no_move:
            return _scored(0.0)
        mine, theirs = _compare(call, ctx, engine, no_move, missing_as_zero)
        return _scored(1.0 if mine - theirs > EPSILON else 0.0, mine, theirs)

    return _run(lift), _run(confidence)


def _stream_differ(call: SavedCall) -> bool | None:
    if _stream_key(call) is None:
        return None  # an unreadable key: the choices count as not known
    try:
        engine = _stream_lineup(call, "engine")
        baseline = _stream_lineup(call, "baseline", nullable=True)
    except _CantError:
        return None
    return None if baseline is None else engine != baseline


# ---- matchup odds


def _check_periods(call: SavedCall, ctx: CallContext, matchup: Matchup) -> None:
    week = saved_week(call)
    if week is None or ctx.calendar is None:
        raise _CantError(Reason.WRONG_PERIODS)
    try:
        first, last = ctx.calendar.bounds(week)
    except ValueError:
        raise _CantError(Reason.WRONG_PERIODS) from None
    low = (first - ctx.calendar.opening).days + 1
    high = (last - ctx.calendar.opening).days + 1
    for side in (matchup.my_periods, matchup.their_periods):
        if not side:
            raise _CantError(Reason.WRONG_PERIODS)
        for text in side:
            try:
                period = int(text)
            except ValueError:
                raise _CantError(Reason.WRONG_PERIODS) from None
            if not low <= period <= high:
                raise _CantError(Reason.WRONG_PERIODS)


def _grade_odds(call: SavedCall, ctx: CallContext, now: datetime) -> tuple[Result, Result]:
    p = call.confidence
    if not 0 <= p <= 1:
        return _cant(Reason.UNREADABLE), _cant(Reason.UNREADABLE)
    try:
        matchup = ctx.matchup
        standings = matchup is not None and matchup.from_standings
        if not ctx.is_espn and not standings:
            raise _CantError(Reason.NOT_ESPN)
        if matchup is None or not matchup.has_opponent:
            raise _CantError(Reason.NO_MATCHUP)
        if matchup.winner is None and standings:
            if now < call.window_end + FINAL_WAIT:
                raise _WaitError(Reason.NO_FINAL)
            raise _CantError(Reason.NO_FINAL)
        if matchup.winner is None:
            raise _WaitError(Reason.NO_WINNER)
        if matchup.winner not in ("home", "away", "tie"):
            raise _CantError(Reason.UNREADABLE)
        if not standings:
            _check_periods(call, ctx, matchup)
        if matchup.winner == "tie":
            raise _CantError(Reason.TIE)
    except _CantError as exc:
        return _cant(exc.reason), _cant(exc.reason)
    except _WaitError as exc:
        waiting = Result(Status.WAITING, exc.reason)
        return waiting, waiting
    y = 1.0 if matchup.winner == matchup.my_side else 0.0
    outcome = CallOutcome(
        recommendation_id=call.id, graded_at=now, followed=None,
        metric_value=COIN_FLIP_BRIER, baseline_value=(p - y) ** 2,
    )  # fmt: skip
    return _scored(outcome.lift, COIN_FLIP_BRIER, (p - y) ** 2), _scored(y)


# ------------------------------------------------------------------------------ one call


def _identity_reason(call: SavedCall) -> Reason | None:
    """Every result needs its call's key and saved week; neither is ever guessed. The one
    exception: a streaming call saved without `lineups` is always "no saved lineups"."""
    kind = call.call_type
    if kind == CallType.STREAM.value and _lineups_raw(call) is _ABSENT:
        return Reason.NO_LINEUPS
    if kind == CallType.LOCK_OR_PASS.value:
        key_ok = _lock_key(call) is not None
    elif kind == CallType.STREAM.value:
        key_ok = _stream_key(call) is not None
    else:
        key_ok = _odds_key_week(call) is not None
    return None if key_ok and saved_week(call) is not None else Reason.UNREADABLE


def grade_call(call: SavedCall, ctx: CallContext, now: datetime) -> CallGrade:
    """Both results of one headline call, plus the second pair with missing rows as sat-out
    games. `now` is read once per run by the caller. The week is only ever the saved one."""
    week = saved_week(call)
    closed = _window_closed(call, now)
    engine_moves = _moves(call.claim) or ()
    baseline_moves = _moves(call.baseline_call) or ()
    waiting = Result(Status.WAITING, Reason.WINDOW_OPEN)
    differ: bool | None = None
    if call.call_type == CallType.LOCK_OR_PASS.value:
        claim, base = _first_action(call.claim), _first_action(call.baseline_call)
        known = claim is not None and base is not None and _lock_key(call) is not None
        differ = claim != base if known else None
    elif call.call_type == CallType.STREAM.value:
        differ = _stream_differ(call)
    if not closed:
        return CallGrade(
            call, week, closed, differ, engine_moves, baseline_moves,
            waiting, waiting, waiting, waiting,
        )  # fmt: skip
    if call.call_type not in {t.value for t in GRADED_TYPES}:
        raise ValueError(f"not a graded call type: {call.call_type}")
    reason = _identity_reason(call)
    if reason is not None:
        bad = _cant(reason)
        return CallGrade(
            call, week, closed, differ, engine_moves, baseline_moves, bad, bad, bad, bad
        )
    if call.call_type == CallType.LOCK_OR_PASS.value:
        lift, conf = _grade_lock(call, ctx, now, False)
        lift2, conf2 = (
            _grade_lock(call, ctx, now, True) if _second_applies(call, now) else (lift, conf)
        )
    elif call.call_type == CallType.STREAM.value:
        lift, conf = _grade_stream(call, ctx, now, False)
        lift2, conf2 = (
            _grade_stream(call, ctx, now, True) if _second_applies(call, now) else (lift, conf)
        )
    elif call.call_type == CallType.MATCHUP_ODDS.value:
        lift, conf = _grade_odds(call, ctx, now)
        lift2, conf2 = lift, conf  # never shown for odds
    else:
        raise ValueError(f"not a graded call type: {call.call_type}")
    return CallGrade(
        call, week, closed, differ, engine_moves, baseline_moves, lift, conf, lift2, conf2
    )


# ----------------------------------------------------------------------- headline calls


def _first_order(call: SavedCall) -> tuple[datetime, str]:
    return (call.created_at, call.key)


def headline_calls(
    calls: Sequence[SavedCall], agent_setup: str = ENGINE_AGENT_SETUP
) -> tuple[list[SavedCall], list[SavedCall]]:
    """(headline calls, repeats) of one producer. Lock or pass: every call is a headline call.
    Streaming: the first call for each league, week and added player. Odds: the first for each
    league and week. First is the earliest `created_at`, then the key that sorts first. A call
    whose key can't be read is its own headline call, so nothing is guessed into another's group.

    One producer is graded at a time (ADR 0046): the engine's pass takes only keys without an
    AI setup, and an AI setup's pass only `ai:` keys naming it, so an AI call and its engine twin
    are never counted together. An AI setup's calls from different report dates share a group:
    each move counts once a week."""
    wanted = None if agent_setup == ENGINE_AGENT_SETUP else agent_setup
    groups: dict[tuple[object, ...], list[SavedCall]] = defaultdict(list)
    for call in calls:
        if ai_setup_of_key(call.key) != wanted:
            continue
        group: tuple[object, ...]
        if call.call_type == CallType.STREAM.value:
            stream = _stream_key(call)
            group = (call.call_type, call.league_id, stream[0], stream[1]) if stream else (
                call.call_type, call.league_id, call.key
            )  # fmt: skip
        elif call.call_type == CallType.MATCHUP_ODDS.value:
            week = _odds_key_week(call)
            group = (call.call_type, call.league_id, week) if week is not None else (
                call.call_type, call.league_id, call.key
            )  # fmt: skip
        else:
            group = (call.call_type, call.league_id, call.key)
        groups[group].append(call)
    heads: list[SavedCall] = []
    repeats: list[SavedCall] = []
    for members in groups.values():
        members.sort(key=_first_order)
        heads.append(members[0])
        repeats.extend(members[1:])
    heads.sort(key=lambda c: (c.call_type, str(c.league_id), *_first_order(c)))
    repeats.sort(key=lambda c: (c.call_type, str(c.league_id), *_first_order(c)))
    return heads, repeats


# ------------------------------------------------------------------------------ summary


@dataclass(frozen=True)
class Counts:
    scored: int
    waiting: int
    cant: Mapping[str, int]  # reason -> calls
    league_weeks: int  # covered by the scored ones


@dataclass(frozen=True)
class Average:
    n: int  # calls averaged
    value: float | None  # None: nothing to average
    league_weeks: int
    interval: tuple[float, float] | None = None  # 95%, only with five league-weeks


@dataclass(frozen=True)
class Bucket:
    low: float
    high: float
    n: int
    mean_confidence: float | None
    mean_y: float | None


@dataclass(frozen=True)
class Brier:
    n: int
    value: float | None
    buckets: tuple[Bucket, ...] | None  # only once there are MIN_GRADED_CALLS results


@dataclass(frozen=True)
class Side:
    """One pair of results: the main one, or the one with missing rows as sat-out games."""

    lift: Counts
    confidence: Counts
    average_all: Average  # every call with scored lift (odds: the one average)
    average_differ: Average | None  # lock or pass and streaming only
    differ_ungraded: int  # differing calls whose lift isn't scored
    brier: Brier


@dataclass(frozen=True)
class TypeSummary:
    call_type: CallType
    headline: int
    repeats: int
    differ_known: int  # closed headline calls whose two choices are both known
    differ_count: int  # of those, how many differ
    main: Side
    second: Side | None  # shown only when it adds a lift or confidence result
    inconclusive_all: bool
    inconclusive_differ: bool
    incomplete: bool
    replay_mismatches: int
    wrong_periods: int


def bootstrap_interval(
    groups: Mapping[tuple[str, int], Sequence[float]],
) -> tuple[float, float] | None:
    """The ADR's 95% interval: resample whole league-weeks (sorted by league ID as text, then
    week) 10,000 times with a fresh `random.Random(0)`; the 250th to the 9,750th sorted average,
    counting from 1. None below five league-weeks."""
    if len(groups) < MIN_LEAGUE_WEEKS:
        return None
    league_weeks = sorted(groups)
    rng = random.Random(0)  # noqa: S311 (a repeatable resample, not security)
    totals = {lw: (sum(groups[lw]), len(groups[lw])) for lw in league_weeks}
    averages = []
    for _ in range(RESAMPLES):
        drawn = rng.choices(league_weeks, k=len(league_weeks))
        total = sum(totals[lw][0] for lw in drawn)
        count = sum(totals[lw][1] for lw in drawn)
        averages.append(total / count)
    averages.sort()
    return averages[249], averages[RESAMPLES - 251]


def _average(pairs: Sequence[tuple[tuple[str, int], float]], *, interval: bool) -> Average:
    if not pairs:
        return Average(0, None, 0)
    groups: dict[tuple[str, int], list[float]] = defaultdict(list)
    for lw, value in pairs:
        groups[lw].append(value)
    return Average(
        len(pairs),
        sum(v for _, v in pairs) / len(pairs),
        len(groups),
        bootstrap_interval(groups) if interval else None,
    )


def _counts(grades: Sequence[CallGrade], pick: str) -> Counts:
    results = [(g, getattr(g, pick)) for g in grades]
    scored = [g for g, r in results if r.status is Status.SCORED]
    cant = Counter(r.reason.value for _, r in results if r.status is Status.CANT_GRADE and r.reason)
    return Counts(
        scored=len(scored),
        waiting=sum(1 for _, r in results if r.status is Status.WAITING),
        cant=dict(sorted(cant.items())),
        league_weeks=len({g.league_week for g in scored}),
    )


def _brier(grades: Sequence[CallGrade], pick: str, *, buckets: bool) -> Brier:
    points = [
        (g.call.confidence, getattr(g, pick).value)
        for g in grades
        if getattr(g, pick).status is Status.SCORED
    ]
    if not points:
        return Brier(0, None, None)
    value = sum((p - y) ** 2 for p, y in points) / len(points)
    if not buckets or len(points) < MIN_GRADED_CALLS:
        return Brier(len(points), value, None)
    members: list[list[tuple[float, float]]] = [[] for _ in range(5)]
    for p, y in points:
        members[sum(1 for edge in BUCKET_EDGES if p >= edge)].append((p, y))  # edge: upper bucket
    edges = (0.0, *BUCKET_EDGES, 1.0)
    made = tuple(
        Bucket(
            edges[i], edges[i + 1], len(m),
            sum(p for p, _ in m) / len(m) if m else None,
            sum(y for _, y in m) / len(m) if m else None,
        )
        for i, m in enumerate(members)
    )  # fmt: skip
    return Brier(len(points), value, made)


def _side(grades: Sequence[CallGrade], *, second: bool, main: bool, odds: bool) -> Side:
    lift_pick, conf_pick = ("lift_all", "confidence_all") if second else ("lift", "confidence")
    scored = [(g, getattr(g, lift_pick)) for g in grades]
    scored = [(g, r) for g, r in scored if r.status is Status.SCORED and r.value is not None]
    pairs = [(g.league_week, r.value) for g, r in scored if r.value is not None]
    differ_pairs = [
        (g.league_week, r.value) for g, r in scored if g.differ is True and r.value is not None
    ]
    ungraded = sum(
        1
        for g in grades
        if g.closed and g.differ is True and getattr(g, lift_pick).status is not Status.SCORED
    )
    return Side(
        lift=_counts(grades, lift_pick),
        confidence=_counts(grades, conf_pick),
        average_all=_average(pairs, interval=main),
        average_differ=None if odds else _average(differ_pairs, interval=main),
        differ_ungraded=0 if odds else ungraded,
        brier=_brier(grades, conf_pick, buckets=main),
    )


def _sign(value: float | None) -> int | None:
    if value is None:
        return None
    return 0 if abs(value) <= EPSILON else (1 if value > 0 else -1)


def _inconclusive(main: Average | None, second: Average | None) -> bool:
    if main is None or second is None:
        return False
    before, after = _sign(main.value), _sign(second.value)
    return before is not None and after is not None and before != after


def summarize(call_type: CallType, grades: Sequence[CallGrade], repeats: int) -> TypeSummary:
    """Everything the command prints for one call type. Call types are never combined."""
    odds = call_type is CallType.MATCHUP_ODDS
    main = _side(grades, second=False, main=True, odds=odds)
    other = _side(grades, second=True, main=False, odds=odds)
    show_second = not odds and (
        other.lift.scored > main.lift.scored or other.confidence.scored > main.confidence.scored
    )
    known = [g for g in grades if g.closed and g.differ is not None]
    differ_count = sum(1 for g in known if g.differ)
    if odds:
        enough = main.average_all.n >= MIN_GRADED_CALLS
    else:
        differing = main.average_differ
        enough = (
            differing is not None
            and differing.n >= MIN_GRADED_CALLS
            and differing.league_weeks >= MIN_LEAGUE_WEEKS
        )
    mismatches = sum(
        1 for g in grades if Reason.REPLAY_MISMATCH in (g.lift.reason, g.confidence.reason)
    )
    periods = sum(1 for g in grades if Reason.WRONG_PERIODS in (g.lift.reason, g.confidence.reason))
    return TypeSummary(
        call_type=call_type,
        headline=len(grades),
        repeats=repeats,
        differ_known=len(known),
        differ_count=differ_count,
        main=main,
        second=other if show_second else None,
        inconclusive_all=show_second and _inconclusive(main.average_all, other.average_all),
        inconclusive_differ=show_second
        and _inconclusive(main.average_differ, other.average_differ),
        incomplete=not enough,
        replay_mismatches=mismatches,
        wrong_periods=periods,
    )
