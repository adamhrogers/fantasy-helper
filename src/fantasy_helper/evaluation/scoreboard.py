"""The scoreboard's rules (ADR 0075): what an add gave over 7 days and since, and whether a take was
right. Pure functions: no database, no clock. `scoreboard_data` loads what they need."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from uuid import UUID

from fantasy_helper.domain.calendar import NBA_TIMEZONE, nba_game_date
from fantasy_helper.evaluation.metrics import bootstrap_interval

DAYS = 7
SETTLED = time(8)  # Eastern, the day after the last day: the morning run has loaded its games
BOX_WAIT = timedelta(hours=48)  # after that, a last day with no box scores is settled as it is
SINCE_GAMES = 3  # by each player, before "since then" says anything
ENOUGH = 20  # finished results behind a number, before it is more than "too early to tell"

TAKE_MARGIN = 1.0  # points a game: closer than this to the app's number is "about as expected"
SHORT_TAKE_DAYS = 7
SHORT_TAKE_GAMES = 3
TAKE_GAMES = 5


class Whose(StrEnum):
    YOU = "you"
    CARTER_DAILY = "Carter's add of the day"
    CARTER_CHAT = "Carter in the chat"
    CARTER_CHANGED = "Carter in the chat, after changing its mind"
    NUMBERS = "the numbers"


class Why(StrEnum):
    """Why a score isn't there."""

    OPEN = "7 days not over"
    FEW_GAMES = "under 3 games since by one of the two"
    NO_GAME = "one of the two didn't play in the 7 days"  # lock-in only: no average to take
    NO_SINCE = "no score since: it names no drop"
    NO_DROP = "nobody dropped in the same move"
    SEVERAL = "several players in one move"
    UNKNOWN_PLAYER = "a player the app doesn't know"
    UNKNOWN_OTHER = "only its comparison, with a player the app doesn't know"
    NO_TIME = "the day he joined isn't known"
    CATEGORIES = "categories league"
    NO_RULES = "league rules missing"
    UNREADABLE = "unreadable call"
    LIVE = "logged during the day"
    KEPT = "an engine move Claude's report kept"
    REPEAT = "repeat of an add already counted"


@dataclass(frozen=True)
class Game:
    """One box score, in the points of the league (or of the takes' league)."""

    tip: datetime
    played: bool
    points: float

    @property
    def day(self) -> date:
        return nba_game_date(self.tip)


Games = Mapping[UUID, Sequence[Game]]


@dataclass(frozen=True)
class Swap:
    """`added` None: standing pat. `dropped` None: an add that names no drop."""

    added: UUID | None
    dropped: UUID | None


@dataclass(frozen=True)
class Add:
    whose: Whose
    league_id: UUID
    start: datetime  # games that tip after this count
    swap: Swap
    other: Swap | None  # what it is compared with: the simple choice, or the numbers' own
    lock_in: bool = False
    suggested: bool = False  # the user's: the app had named him that morning
    about: frozenset[UUID] = frozenset()  # standing pat: the players the question was about


@dataclass(frozen=True)
class Score:
    value: float | None
    why: Why | None = None  # set exactly when there is no value


@dataclass(frozen=True)
class AddScore:
    add: Add
    week: Score
    since: Score
    other_week: Score | None  # the same for `other`
    other_since: Score | None


def last_day(start: datetime) -> date:
    return nba_game_date(start) + timedelta(days=DAYS - 1)


def settled(last: date, now: datetime, boxes_through: date | None) -> bool:
    """Whether every game up to that day is over and, unless it's long past, loaded."""
    close = datetime.combine(last + timedelta(days=1), SETTLED, NBA_TIMEZONE)
    if now < close:
        return False
    return (boxes_through is not None and boxes_through >= last) or now >= close + BOX_WAIT


def _mean(games: Iterable[Game]) -> tuple[int, float]:
    points = [g.points for g in games if g.played]
    return len(points), sum(points) / len(points) if points else 0.0


def _after(games: Games, player: UUID, start: datetime) -> list[Game]:
    return [g for g in games.get(player, ()) if g.tip > start]


def _week(swap: Swap, add: Add, games: Games) -> Score:
    if swap.added is None:
        return Score(0.0)
    last, total = last_day(add.start), 0.0
    for player, sign in ((swap.added, 1), (swap.dropped, -1)):
        if player is None:
            continue
        his = [g for g in _after(games, player, add.start) if g.day <= last]
        if add.lock_in:
            n, mean = _mean(his)
            if n == 0:
                return Score(None, Why.NO_GAME)
            total += sign * mean
        else:
            total += sign * sum(g.points for g in his if g.played)
    return Score(total)


def _since(swap: Swap, add: Add, games: Games) -> Score:
    if swap.added is None:
        return Score(0.0)
    if swap.dropped is None:
        return Score(None, Why.NO_SINCE)
    added = _mean(_after(games, swap.added, add.start))
    dropped = _mean(_after(games, swap.dropped, add.start))
    if min(added[0], dropped[0]) < SINCE_GAMES:
        return Score(None, Why.FEW_GAMES)
    return Score(added[1] - dropped[1])


def score_add(add: Add, games: Games, now: datetime, boxes_through: date | None) -> AddScore:
    over = settled(last_day(add.start), now, boxes_through)

    def week(swap: Swap) -> Score:
        return _week(swap, add, games) if over else Score(None, Why.OPEN)

    return AddScore(
        add,
        week=week(add.swap),
        since=_since(add.swap, add, games),
        other_week=None if add.other is None else week(add.other),
        other_since=None if add.other is None else _since(add.other, add, games),
    )


def count_once(adds: Sequence[Add]) -> tuple[list[Add], int]:
    """The adds that count, oldest first, and how many repeats were left out."""
    kept: list[Add] = []
    last: dict[tuple[Whose, UUID, Swap, frozenset[UUID]], datetime] = {}
    for add in sorted(adds, key=lambda a: a.start):
        key = (add.whose, add.league_id, add.swap, add.about)
        before = last.get(key)
        again = add.whose is Whose.CARTER_DAILY and (
            before is not None
            and nba_game_date(add.start) >= nba_game_date(before) + timedelta(days=DAYS)
        )
        if before is None or again:
            kept.append(add)
            last[key] = add.start
    return kept, len(adds) - len(kept)


@dataclass(frozen=True)
class Mean:
    n: int
    value: float | None
    interval: tuple[float, float] | None = None
    ahead: int = 0  # how many of them were above 0

    @property
    def early(self) -> bool:
        return self.n < ENOUGH


def average(pairs: Sequence[tuple[Add, float]]) -> Mean:
    if not pairs:
        return Mean(0, None)
    weeks: dict[tuple[str, int], list[float]] = defaultdict(list)
    for add, value in pairs:
        day = nba_game_date(add.start)
        weeks[str(add.league_id), (day - timedelta(days=day.weekday())).toordinal()].append(value)
    values = [v for _, v in pairs]
    return Mean(
        len(values),
        sum(values) / len(values),
        bootstrap_interval(weeks),
        sum(v > 0 for v in values),
    )


@dataclass(frozen=True)
class Line:
    """One average on the board, over the adds with that score. `other` is what it was compared
    with, over the same adds, and `lead` is the first less the second."""

    mean: Mean
    other: Mean | None
    lead: Mean | None
    missing: Mapping[Why, int]


def line(scores: Sequence[AddScore], *, since: bool) -> Line:
    mine: list[tuple[Add, float]] = []
    pairs: list[tuple[Add, float, float]] = []
    missing: Counter[Why] = Counter()
    compared = any(s.add.other is not None for s in scores)
    for s in scores:
        score, other = (s.since, s.other_since) if since else (s.week, s.other_week)
        if score.value is None:
            missing[score.why or Why.UNREADABLE] += 1
            continue
        mine.append((s.add, score.value))
        if other is not None and other.value is not None:
            pairs.append((s.add, score.value, other.value))
    return Line(
        average(mine),
        average([(a, o) for a, _, o in pairs]) if compared else None,
        average([(a, v - o) for a, v, o in pairs]) if compared else None,
        dict(missing),
    )


# ------------------------------------------------------------------------------- takes


class Verdict(StrEnum):
    RIGHT = "right"
    EXPECTED = "about as expected"
    WRONG = "wrong"


class NoVerdict(StrEnum):
    NO_DIRECTION = "no better or worse on it"
    NO_NUMBER = "the app had no number for him then"
    EARLY = "too early"
    FEW_GAMES = "it ended with too few games"
    NO_SCORING = "no points league to score it in"


@dataclass(frozen=True)
class TakeWindow:
    """When a take holds: games that tip after `start`, up to and including `end`."""

    start: datetime
    end: datetime
    short: bool  # a 7 day take

    @property
    def needs(self) -> int:
        return SHORT_TAKE_GAMES if self.short else TAKE_GAMES


@dataclass(frozen=True)
class TakeScore:
    verdict: Verdict | None
    why: NoVerdict | None  # set exactly when there is no verdict
    over: bool
    games: int = 0
    expected: float | None = None
    actual: float | None = None
    luck: float | None = None  # the share of all players the same direction was right about


def verdict(gap: float, sign: int) -> Verdict:
    """`gap`: what he did less what the app expected. `sign`: 1 for better, -1 for worse."""
    if gap * sign > TAKE_MARGIN:
        return Verdict.RIGHT
    return Verdict.WRONG if gap * sign < -TAKE_MARGIN else Verdict.EXPECTED


def score_take(
    player: UUID,
    sign: int | None,
    window: TakeWindow,
    expected: Mapping[UUID, float],
    judged: frozenset[UUID],
    games: Games,
    now: datetime,
    boxes_through: date | None,
) -> TakeScore:
    """`expected`: the app's number for everyone when the take was written. `judged`: who had
    played enough by then to be part of the luck check."""
    over = now > window.end and settled(nba_game_date(window.end), now, boxes_through)
    if sign is None:
        return TakeScore(None, NoVerdict.NO_DIRECTION, over)
    if player not in expected:
        return TakeScore(None, NoVerdict.NO_NUMBER, over)

    def since(pid: UUID) -> tuple[int, float]:
        return _mean(g for g in games.get(pid, ()) if window.start < g.tip <= window.end)

    n, actual = since(player)
    if n < window.needs:
        why = NoVerdict.FEW_GAMES if over else NoVerdict.EARLY
        return TakeScore(None, why, over, n, expected[player])
    others = []
    for pid in judged & expected.keys():
        count, average_ = since(pid)
        if count >= window.needs:
            others.append(verdict(average_ - expected[pid], sign) is Verdict.RIGHT)
    return TakeScore(
        verdict(actual - expected[player], sign), None, over, n, expected[player], actual,
        sum(others) / len(others) if others else None,
    )  # fmt: skip


@dataclass(frozen=True)
class Tally:
    counts: Mapping[Verdict, int] = field(default_factory=dict)
    luck: float | None = None

    @property
    def n(self) -> int:
        return sum(self.counts.values())


def tally(scores: Sequence[TakeScore]) -> Tally:
    done = [s for s in scores if s.verdict is not None]
    luck = [s.luck for s in done if s.luck is not None]
    return Tally(
        Counter(s.verdict for s in done if s.verdict is not None),
        sum(luck) / len(luck) if luck else None,
    )
