"""Load the scoreboard (ADR 0075): the user's adds, Carter's and the numbers', and the user's takes,
each handed to `scoreboard`'s rules. Reads only, saves nothing, makes no model call."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE, nba_game_date
from fantasy_helper.domain.league import League, LeagueFormat, Platform, ScoringRules, ScoringType
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.recommendations import AI_KEY_PREFIX, Action, CallType
from fantasy_helper.domain.takes import SavedTake
from fantasy_helper.engine.scoring import game_points
from fantasy_helper.engine.season_value import fringe, rest_of_season
from fantasy_helper.evaluation import metrics, scoreboard
from fantasy_helper.evaluation.scoreboard import (
    Add,
    AddScore,
    Game,
    NoVerdict,
    Swap,
    TakeScore,
    TakeWindow,
    Whose,
    Why,
)
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.storage.repositories import league_data, nba, players, takes
from fantasy_helper.storage.repositories import leagues as leagues_repo
from fantasy_helper.storage.repositories import recommendations as registry
from fantasy_helper.storage.tables import PlayerGameStatRow, RecommendationRow, stat_line

log = get_logger(__name__)

LIVE_SETUP = "live"  # calls logged when the numbers change during the day
JOIN_DAYS = 7  # how long after a waiver claim he may first show on the saved rosters
LUCK_GAMES = 3  # before the take, to be part of the luck check

# What the app said that could have given the user the idea.
SUGGESTIONS = (CallType.ADD_DROP, CallType.STREAM)


@dataclass(frozen=True)
class Board:
    adds: tuple[AddScore, ...]  # every add that counts, oldest first
    left_out: Mapping[Whose, Mapping[Why, int]]
    not_adds: Mapping[Why, int]  # saved add calls that are none of the three sides'
    numbers_since: Mapping[UUID, datetime]  # each league's first add from the numbers
    takes: tuple[tuple[SavedTake, TakeScore], ...]
    take_league: str | None  # whose scoring the takes are in
    boxes_through: date | None
    leagues: Mapping[UUID, League]
    names: Mapping[UUID, str]


@dataclass
class _Found:
    adds: list[Add] = field(default_factory=list)
    left_out: dict[Whose, Counter[Why]] = field(default_factory=lambda: defaultdict(Counter))
    not_adds: Counter[Why] = field(default_factory=Counter)


def load(session: Session, owner_id: UUID, now: datetime) -> Board:
    leagues = {lg.id: lg for lg in leagues_repo.list_for_user(session, owner_id)}
    scoring: dict[UUID, ScoringRules] = {}
    lock_in: set[UUID] = set()
    unscored: dict[UUID, Why] = {}
    for lid in leagues:
        try:
            found_rules = league_data.latest_rules(session, lid)
        except ValidationError:
            found_rules = None
        if found_rules is None:
            unscored[lid] = Why.NO_RULES
        elif found_rules[1].scoring.scoring_type is not ScoringType.POINTS:
            unscored[lid] = Why.CATEGORIES
        else:
            scoring[lid] = found_rules[1].scoring
            if found_rules[1].format is LeagueFormat.LOCK_IN:
                lock_in.add(lid)

    found = _Found()
    calls = registry.shown_calls(session, list(leagues), [t.value for t in SUGGESTIONS])
    for row in calls:
        if row.call_type == CallType.ADD_DROP.value:
            _read_call(row, found, unscored, lock_in)
    suggested = _Suggested(calls)
    for league in leagues.values():
        _read_pickups(session, league, found, unscored, lock_in, suggested)

    names = _keep_known(session, found)
    kept: list[Add] = []
    by_whose: dict[Whose, list[Add]] = defaultdict(list)
    for add in found.adds:
        by_whose[add.whose].append(add)
    for whose, his in by_whose.items():
        once, repeats = scoreboard.count_once(his)
        kept += once
        if repeats:
            found.left_out[whose][Why.REPEAT] += repeats

    # Box scores once a season, points once a league.
    boxes = {s: _Boxes(session, s) for s in {lg.season for lg in leagues.values()}}
    scores = []
    for lid in {a.league_id for a in kept}:
        box = boxes[leagues[lid].season]
        his = [a for a in kept if a.league_id == lid]
        wanted = {p for a in his for s in (a.swap, a.other) for p in _players(s)}
        games = box.games(scoring[lid], wanted)
        scores += [scoreboard.score_add(a, games, now, box.through) for a in his]
    scores.sort(key=lambda s: (s.add.start, str(s.add.swap.added)))

    saved = takes.list_for_user(session, owner_id)
    take_league = _take_league(leagues.values(), scoring)
    graded = _score_takes(
        session, saved, None if take_league is None else scoring[take_league.id], boxes, now
    )
    first: dict[UUID, datetime] = {}
    for add in kept:
        if add.whose is Whose.NUMBERS:
            first[add.league_id] = min(add.start, first.get(add.league_id, add.start))
    log.info("scoreboard", adds=len(scores), takes=len(saved))
    return Board(
        adds=tuple(scores),
        left_out={w: dict(c) for w, c in found.left_out.items()},
        not_adds=dict(found.not_adds),
        numbers_since=first,
        takes=tuple(zip(saved, graded, strict=True)),
        take_league=None if take_league is None else take_league.name,
        boxes_through=max((b.through for b in boxes.values() if b.through), default=None),
        leagues=leagues,
        names=names,
    )


def _players(swap: Swap | None) -> list[UUID]:
    return [] if swap is None else [p for p in (swap.added, swap.dropped) if p is not None]


def _keep_known(session: Session, found: _Found) -> dict[UUID, str]:
    """Drop the adds naming a player who has since been merged into another: a saved call keeps the
    old ID (ADR 0041), so his games would look missed. Returns everyone's name."""
    ids = {p for a in found.adds for s in (a.swap, a.other) for p in _players(s)}
    names = {pid: name for pid, (name, _) in players.names_and_teams(session, list(ids)).items()}
    known = []
    for add in found.adds:
        if any(p not in names for p in _players(add.swap)):
            found.left_out[add.whose][Why.UNKNOWN_PLAYER] += 1
        elif any(p not in names for p in _players(add.other)):
            found.left_out[add.whose][Why.UNKNOWN_OTHER] += 1
            known.append(replace(add, other=None))
        else:
            known.append(add)
    found.adds = known
    return names


# --------------------------------------------------------------------------- the app's calls


def _swap(claim: object) -> Swap | None:
    """None when the saved moves aren't one add with at most one drop, or nothing at all."""
    moves = metrics.claim_moves(claim)
    if not moves:
        pat = isinstance(claim, dict) and claim.get("moves") == []
        return Swap(None, None) if pat else None
    adds = [p for action, p in moves if action == Action.ADD.value]
    drops = [p for action, p in moves if action == Action.DROP.value]
    if len(adds) != 1 or len(drops) > 1 or len(adds) + len(drops) != len(moves):
        return None
    return Swap(adds[0], drops[0] if drops else None)


def _side(row: RecommendationRow) -> Whose | Why:
    """Whose add a saved call is, read from its key, or why it is nobody's."""
    setup = (row.producer or {}).get("agent_setup")
    if setup == LIVE_SETUP:
        return Why.LIVE
    if row.dedupe_key.startswith("season_add:"):
        return Whose.NUMBERS if setup == metrics.ENGINE_AGENT_SETUP else Why.UNREADABLE
    parts = row.dedupe_key.split(":")
    if parts[0] != AI_KEY_PREFIX or len(parts) < 4:
        return Why.UNREADABLE
    rest = parts[3:]
    if rest == ["add"]:
        return Whose.CARTER_DAILY
    if len(rest) == 2 and rest[1] in ("first", "changed"):
        return Whose.CARTER_CHAT if rest[1] == "first" else Whose.CARTER_CHANGED
    return Why.KEPT


def _read_call(
    row: RecommendationRow, found: _Found, unscored: Mapping[UUID, Why], lock_in: set[UUID]
) -> None:
    whose = _side(row)
    if isinstance(whose, Why):
        found.not_adds[whose] += 1
        return
    swap, other = _swap(row.claim), _swap(row.baseline_call)
    stands_pat = whose in (Whose.CARTER_CHAT, Whose.CARTER_CHANGED)  # nobody else can
    if swap is None or (swap.added is None and not stands_pat):
        found.left_out[whose][Why.UNREADABLE] += 1
        return
    if other is not None and other.added is None and not stands_pat:
        other = None  # the simple choice had nobody
    if why := unscored.get(row.league_id):
        found.left_out[whose][why] += 1
        return
    if whose is Whose.NUMBERS and swap.dropped is None:
        found.left_out[whose][Why.NO_DROP] += 1
        return
    found.adds.append(
        Add(
            whose, row.league_id, row.created_at, swap, other,
            lock_in=row.league_id in lock_in,
            about=_asked_about(row.detail) if swap.added is None else frozenset(),
        )
    )  # fmt: skip


def _asked_about(detail: object) -> frozenset[UUID]:
    """The players a chat question offered to add or drop, so two answers to stand pat about
    different players are two calls."""
    out = set()
    for side in ("offered", "drops"):
        rows = detail.get(side) if isinstance(detail, dict) else None
        for row in rows if isinstance(rows, list) else ():
            with suppress(KeyError, TypeError, ValueError):
                out.add(UUID(row["player_id"]))
    return frozenset(out)


class _Suggested:
    """When the app first named each player, by league. A streaming move is logged once a week
    however many mornings show it (ADR 0041), so it holds to that week's Sunday; anything else
    for its Eastern day. A call logged during the day isn't the morning's."""

    def __init__(self, calls: Iterable[RecommendationRow]) -> None:
        self.on: dict[tuple[UUID, UUID, date], datetime] = {}
        self.week: dict[tuple[UUID, UUID, date], datetime] = {}
        for row in calls:
            if (row.producer or {}).get("agent_setup") == LIVE_SETUP:
                continue
            day = nba_game_date(row.created_at)
            stream = row.call_type == CallType.STREAM.value
            for action, pid in metrics.claim_moves(row.claim):
                if action == Action.ADD.value and stream:
                    self.week.setdefault((row.league_id, pid, _monday(day)), row.created_at)
                elif action == Action.ADD.value:
                    self.on.setdefault((row.league_id, pid, day), row.created_at)

    def before(self, league_id: UUID, player: UUID, moved: datetime) -> bool:
        day = nba_game_date(moved)
        named = (
            self.on.get((league_id, player, day)),
            self.week.get((league_id, player, _monday(day))),
        )
        return any(at is not None and at < moved for at in named)


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


# ------------------------------------------------------------------------- the user's own adds


def _read_pickups(
    session: Session,
    league: League,
    found: _Found,
    unscored: Mapping[UUID, Why],
    lock_in: set[UUID],
    suggested: _Suggested,
) -> None:
    team = league.my_team_external_id
    if team is None:
        return
    pickups = league_data.pickups(session, league.id, team)
    left_out = found.left_out[Whose.YOU]
    if why := unscored.get(league.id):
        if pickups:
            left_out[why] += len(pickups)
        return
    ids: dict[str, dict[str, UUID]] = {}
    for source in {p.source for p in pickups}:
        wanted = {x for p in pickups if p.source == source for x in (*p.added, *p.dropped)}
        ids[source] = players.resolve_external(session, source, sorted(wanted))
    on_team = league_data.days_on_team(session, league.id, team)
    for p in pickups:
        if len(p.added) > 1 or len(p.dropped) > 1:
            left_out[Why.SEVERAL] += 1
            continue
        if not p.dropped:
            left_out[Why.NO_DROP] += 1
            continue
        added, dropped = ids[p.source].get(p.added[0]), ids[p.source].get(p.dropped[0])
        if added is None or dropped is None:
            left_out[Why.UNKNOWN_PLAYER] += 1
            continue
        start = p.proposed_at
        if start is not None and p.waiver:
            start = _joined(on_team.get(added, ()), nba_game_date(start))
        if start is None or p.proposed_at is None:
            left_out[Why.NO_TIME] += 1
            continue
        found.adds.append(
            Add(
                Whose.YOU, league.id, start, Swap(added, dropped), None,
                lock_in=league.id in lock_in,
                suggested=suggested.before(league.id, added, p.proposed_at),
            )
        )  # fmt: skip


def _joined(days: Sequence[date], claimed: date) -> datetime | None:
    """The start of the first saved day he was on the team after a waiver claim. Someone claimed
    back the day he was dropped was still on that morning's roster, so that day doesn't count."""
    if claimed - timedelta(days=1) in days:
        days = [d for d in days if d > claimed]
    for day in days:
        if claimed <= day <= claimed + timedelta(days=JOIN_DAYS):
            return datetime.combine(day, time(0), NBA_TIMEZONE)
    return None


# -------------------------------------------------------------------------------- box scores


class _Boxes:
    """One season's box scores, read once."""

    def __init__(self, session: Session, season: int) -> None:
        self.tips = nba.tips(session, season)
        self.rows: dict[UUID, list[PlayerGameStatRow]] = defaultdict(list)
        self.through: date | None = None
        for row in nba.box_scores(session, season):
            self.rows[row.player_id].append(row)
            self.through = max(row.game_date, self.through or row.game_date)

    def games(
        self, scoring: ScoringRules, wanted: Iterable[UUID] | None = None
    ) -> dict[UUID, list[Game]]:
        return {
            pid: [
                Game(
                    self.tips[r.game_id], r.played,
                    game_points(stat_line(r), scoring) if r.played else 0.0,
                )
                for r in self.rows.get(pid, ())
            ]
            for pid in (self.rows if wanted is None else wanted)
        }  # fmt: skip


# ------------------------------------------------------------------------------------- takes


def _take_league(leagues: Iterable[League], scoring: Mapping[UUID, ScoringRules]) -> League | None:
    points = [lg for lg in leagues if lg.id in scoring]
    return min(
        points, key=lambda lg: (lg.platform is not Platform.ESPN, lg.name, str(lg.id)), default=None
    )


def _score_takes(
    session: Session,
    saved: Sequence[SavedTake],
    scoring: ScoringRules | None,
    boxes: dict[int, _Boxes],
    now: datetime,
) -> list[TakeScore]:
    replaced_at = {s.take.supersedes_id: s.take.created_at for s in saved if s.take.supersedes_id}
    points: dict[int, dict[UUID, list[Game]]] = {}
    out = []
    for s in saved:
        take = s.take
        end = take.created_at + timedelta(days=take.horizon) if take.horizon else s.season_last_tip
        replaced = replaced_at.get(take.id)
        if replaced is not None:
            end = replaced if end is None else min(end, replaced)
        season = take.season or nba.season_under_way(session, take.created_at)
        if take.direction is None or scoring is None or season is None or end is None:
            why = NoVerdict.NO_DIRECTION
            if take.direction is not None:
                why = NoVerdict.NO_SCORING if scoring is None else NoVerdict.NO_NUMBER
            out.append(TakeScore(None, why, over=end is not None and now > end))
            continue
        if season not in points:
            if season not in boxes:
                boxes[season] = _Boxes(session, season)
            points[season] = boxes[season].games(scoring)
        games = points[season]
        expected, judged = expected_points(session, take.created_at, scoring, games)
        window = TakeWindow(take.created_at, end, take.horizon == scoreboard.SHORT_TAKE_DAYS)
        out.append(
            scoreboard.score_take(
                take.player_id,
                take.direction.sign,
                window,
                expected,
                judged,
                games,
                now,
                boxes[season].through,
            )
        )
    return out


def expected_points(
    session: Session, at: datetime, scoring: ScoringRules, games: Mapping[UUID, Sequence[Game]]
) -> tuple[dict[UUID, float], frozenset[UUID]]:
    """What the app expected of everyone a game at a past moment: `player_numbers.load`'s fantasy
    points, for all players at once (a test holds the two together). Also who had played
    `LUCK_GAMES` by then."""
    today = at.astimezone(NBA_TIMEZONE).date()
    before = {
        pid: [{"points": g.points} for g in his if g.played and g.day < today]
        for pid, his in games.items()
    }
    snapshot = nba.latest_projection_snapshot(
        session, Provider.ESPN, ProjectionScope.SEASON, None, at
    )
    projected: dict[UUID, dict[str, float]] = {}
    if snapshot is not None:
        projected = {
            row.player_id: {"points": game_points(stat_line(row), scoring)}
            for row in nba.projection_rows(session, snapshot)
        }
    active = {pid for pid, his in before.items() if his}
    stand_in = fringe([projected[pid] for pid in sorted(active & projected.keys())])
    expected = {}
    for pid in active | projected.keys():
        his = before.get(pid, [])
        parts = rest_of_season(his, projected.get(pid) or (stand_in if his else None))
        if parts:
            expected[pid] = parts["points"]
    return expected, frozenset(p for p, his in before.items() if len(his) >= LUCK_GAMES)
