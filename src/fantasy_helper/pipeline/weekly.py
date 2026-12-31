"""`fh run weekly`: the weekly overview, built entirely by code (M2).

Per league, for the rest of the matchup week:
- both teams' started games projected (daily lineups; lock-in leagues count each starter's game
  under optimal locking), and the win probability
- games and startable games per day
- replacement level and value over replacement
- streaming moves within the league's add limit (daily-lineup points leagues), only dropping
  players who are replaceable on their season average
- the FactSheet (append-only) and the league's player values (replaced), ADR 0020

The moves and the matchup forecast are calls: logged in the registry before tip-off (ADR 0005).
The daily run usually logs both first (`pipeline.stream_calls`, ADR 0048; `pipeline.odds_calls`,
ADR 0054): a call it already logged is found by its key and shown as logged, never added twice.
"""

import math
import statistics
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from fantasy_helper.domain.facts import (
    FactAdds,
    FactDay,
    FactHeadToHead,
    FactHeadToHeadPlayer,
    FactHeadToHeadRow,
    FactLeftOut,
    FactMatchup,
    FactNoGames,
    FactPlayedGame,
    FactPlayer,
    FactSheet,
    FactTotalCheck,
    HeadToHeadStatus,
    LeftOut,
    SheetKind,
)
from fantasy_helper.domain.holds import Hold
from fantasy_helper.domain.league import League, LineupMode
from fantasy_helper.domain.ports import Clock, SystemClock
from fantasy_helper.domain.recommendations import Recommendation
from fantasy_helper.domain.reports import ReportDocument
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.domain.screens import PointRange, Swing
from fantasy_helper.domain.totals import RunningTotals, TeamTotals
from fantasy_helper.domain.users import User
from fantasy_helper.engine.distributions import settled
from fantasy_helper.engine.head_to_head import RankedInput, pair_by_rank
from fantasy_helper.engine.lock_in import week_value
from fantasy_helper.engine.recap import DAY_TOLERANCE
from fantasy_helper.engine.running_totals import running_totals
from fantasy_helper.engine.schedule import PlayerWeek, WeekProjection, fill_day, project_week
from fantasy_helper.engine.schedule import starting_slots as expand_slots
from fantasy_helper.engine.win_probability import likely_range, win_probability
from fantasy_helper.facts.weekly import (
    BENCHED,
    TeamWeek,
    WeeklySheet,
    WeekPlayer,
    distribution_for_count,
    load_weekly,
)
from fantasy_helper.observability.events import RunEvents
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.ingest import (
    PLATFORM_NAMES,
    IngestReport,
    LeagueResult,
    phone_summary,
    run_ingest,
)
from fantasy_helper.pipeline.odds_calls import logged_forecast, odds_call, odds_key
from fantasy_helper.pipeline.preflight import held_problems, preflight
from fantasy_helper.pipeline.retry import classify_exception, outcome
from fantasy_helper.pipeline.stream_calls import fact_moves, stream_calls
from fantasy_helper.pipeline.stream_setup import (
    StreamSetup,
    by_player_id,
    stream_setup,
    team_by_player_id,
)
from fantasy_helper.registry.calls import log_call
from fantasy_helper.reports.weekly import weekly_report
from fantasy_helper.storage.raw_store import RawStore
from fantasy_helper.storage.repositories import leagues, nba, read_models, recommendations
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.repositories.team_forecasts import TeamForecast
from fantasy_helper.storage.tables import PlayerGameStatRow

log = get_logger(__name__)
FREE_AGENTS_IN_SHEET = 12
# Our banked points should match ESPN's daily totals exactly (same box scores, same lineups);
# a gap past this means a lineup or box score is off. The daily recap's tolerance, so the two
# reports never disagree about whether a total matches.
BANKED_TOLERANCE = DAY_TOLERANCE


@dataclass
class LeagueWeekly:
    league: League
    sheet: FactSheet | None = None
    report: ReportDocument | None = None
    calls: int = 0
    new_calls: int = 0
    failure: FailureKind | None = None
    # The signed, unrounded gap (ours minus the platform's) of the banked-points check that is
    # furthest off, either team's; None with no checks (so the warning fires when the card does).
    banked_gap: float | None = None
    period_mismatch: bool = False  # ESPN's matchup began before our week: no forecast
    held: tuple[Hold, ...] = ()  # why no move or forecast was made or logged (ADR 0057)
    check_failure: FailureKind | None = None  # what stopped the check itself


@dataclass
class WeeklyResult:
    ingest: IngestReport
    leagues: list[LeagueWeekly] = field(default_factory=list)

    @property
    def reports(self) -> list[ReportDocument]:
        return [lg.report for lg in self.leagues if lg.report is not None]

    def retryable_failures(self) -> int:
        parts = [lg.failure for lg in self.ingest.leagues]
        parts += [kind for lg in self.leagues for kind in (lg.failure, lg.check_failure)]
        return sum(1 for f in parts if f is not None and f.retryable)


def run_weekly(
    session: Session,
    client: httpx.Client,
    *,
    store: RawStore,
    user: User,
    key: bytes,
    clock: Clock | None = None,
    events: RunEvents | None = None,
) -> WeeklyResult:
    clock = clock or SystemClock()
    ingest = run_ingest(
        session, client, store=store, user=user, key=key, clock=clock, events=events
    )
    result = WeeklyResult(ingest=ingest)
    now = clock.now()
    failed = {lg.league.id: lg.failure for lg in ingest.leagues if lg.failure}
    loaded = {lg.league.id: lg for lg in ingest.leagues}
    box_scores: dict[int, list[PlayerGameStatRow]] = {}  # one load per season, shared by leagues
    for league in leagues.list_for_user(session, user.id):
        if league.id in failed:
            result.leagues.append(LeagueWeekly(league, failure=failed[league.id]))
            continue
        if league.season not in box_scores:
            box_scores[league.season] = nba.box_scores(session, league.season)
        try:
            with session.begin_nested():
                result.leagues.append(
                    _league_week(
                        session,
                        league,
                        user,
                        now,
                        box_scores[league.season],
                        loaded=loaded.get(league.id),
                    )
                )
        except Exception as exc:
            kind = classify_exception(exc)
            log.error("weekly_league_failed", platform=league.platform.value, kind=kind.value)
            result.leagues.append(LeagueWeekly(league, failure=kind))
    if events is not None:
        done = [lg for lg in result.leagues if lg.failure is None]
        moves = sum(len(lg.sheet.moves) for lg in done if lg.sheet)
        events.step(
            "Weekly overview built",
            f"{len(done)} of {len(result.leagues)} leagues; {moves} streaming moves; "
            f"{sum(lg.new_calls for lg in done)} calls newly logged.",
        )
    return result


def _weeks(players: Sequence[WeekPlayer], points: bool) -> list[PlayerWeek]:
    return [p.week if points else distribution_for_count(p.week) for p in players]


def _project(
    sheet: WeeklySheet, team: TeamWeek, points: bool, *, opponent: bool = False
) -> WeekProjection:
    slots = sheet.rules.roster_slots
    if sheet.rules.lineup_mode is not LineupMode.LOCK_IN:
        return project_week(_weeks(team.active, points), slots)
    # Lock-in: each starter counts one game, the one optimal locking would keep, or the one the
    # user says was locked (ADR 0034, 0037): that score is known, so it carries no spread. A game
    # already played counts only for a player in the lineup: played on the bench, it never could.
    values = {p.player_id: lock_in_value(p, untold_spread=opponent) for p in team.active}
    chosen = fill_day(
        [(p.player_id, p.positions, values[p.player_id][0]) for p in team.active
         if _may_play(p) or p.locked_points is not None
         or (p.slot not in BENCHED and (p.lockable_points is not None or p.played_points))],
        expand_slots(slots),
        first={p.player_id for p in team.active if p.locked_points is not None},
    )  # fmt: skip
    by_id = {p.player_id: p for p in team.active}
    return WeekProjection(
        started={
            pid: by_id[pid].week.games[0][:1]
            if _may_play(by_id[pid]) and by_id[pid].locked_points is None
            else ()
            for pid in chosen
        },
        points=sum(values[pid][0] for pid in chosen),
        variance=sum(values[pid][1] for pid in chosen),
        games=sum(len(p.week.games) for p in team.active),
        startable=len(chosen),
    )


def _may_play(p: WeekPlayer) -> bool:
    """Whether he has a game left that he may play, not only games he is expected to miss."""
    return any(g.play_probability > 0 for _, g in p.week.games)


def lock_in_value(p: WeekPlayer, *, untold_spread: bool = False) -> tuple[float, float]:
    """One lock-in starter's week as (expected score, variance) of the game that counts.

    A tapped lock is that game's score. With games left or a game he can still lock, it's the
    engine's optimal-locking value. Done for the week with nothing tapped, his last game counts
    (the platform's default), unless he locked an earlier one without anyone saying so: for my
    team, untapped means not locked; for the opponent (`untold_spread`) it means not known, so
    the spread of the games he has played is kept (ADR 0037)."""
    if p.locked_points is not None:
        return p.locked_points, 0.0
    left = _may_play(p)  # a player out for the rest of the week is done for it
    if untold_spread and not left and p.played_points:
        # Done for the week: his last game is still "lockable" (no later game closes it), but
        # an earlier lock nobody told us about is as likely, so the spread stays.
        return p.played_points[-1], statistics.pvariance(p.played_points)
    if left or p.lockable_points is not None:
        return week_value(
            [d for _, d in p.week.games] if left else [],
            latest=p.lockable_points,
            # If he sits the rest, the last game he played counts, unless that was on the bench.
            last_played=p.played_points[-1] if p.played_points and p.slot not in BENCHED else 0.0,
            seed=p.player_id.int % 2**31,
        )
    return (p.played_points[-1], 0.0) if p.played_points else (0.0, 0.0)


def _running_totals(
    ws: WeeklySheet, mine: WeekProjection, theirs: WeekProjection | None
) -> RunningTotals | None:
    """Both teams' running points over the week for the chart: banked so far (solid), then the
    projection for the days left (dotted). Only where the totals are real: a points league with
    daily lineups, an opponent, and a stored lineup for every finished day. A lock-in league
    counts one locked game per starter, not daily points, so it has none (ADR 0033, 0037)."""
    if ws.rules.lineup_mode is not LineupMode.DAILY or ws.opponent is None or theirs is None:
        return None
    whole_week = ws.from_day == ws.week_start  # nothing banked yet
    mine_banked = {} if whole_week else ws.my_banked_by_day
    theirs_banked = {} if whole_week else ws.their_banked_by_day
    if mine_banked is None or theirs_banked is None:
        return None
    every_value = (
        *mine_banked.values(), *theirs_banked.values(),
        *mine.points_by_day.values(), *theirs.points_by_day.values(),
    )  # fmt: skip
    if not any(v != 0 for v in every_value):
        return None  # all zeros (days with nothing count as 0.0): a flat line says nothing

    def team(
        name: str, is_mine: bool, banked: dict[date, float], rest: WeekProjection
    ) -> TeamTotals:
        points = running_totals(ws.week_start, ws.week_end, ws.from_day, banked, rest.points_by_day)
        return TeamTotals(name=name, mine=is_mine, points=points)

    return RunningTotals(
        teams=(
            team(ws.mine.name, True, mine_banked, mine),
            team(ws.opponent.name, False, theirs_banked, theirs),
        )
    )


def banked_checks(ws: WeeklySheet) -> tuple[FactTotalCheck, ...]:
    """Each team's banked points next to ESPN's own, where both are known."""
    platform = PLATFORM_NAMES[ws.league.platform]
    checks = []
    if ws.my_banked is not None and ws.my_banked_reported is not None:
        checks.append(FactTotalCheck(
            name=ws.mine.name, mine=True, ours=ws.my_banked, reported=ws.my_banked_reported,
            platform=platform,
        ))  # fmt: skip
    if ws.opponent and ws.their_banked is not None and ws.their_banked_reported is not None:
        checks.append(FactTotalCheck(
            name=ws.opponent.name, mine=False, ours=ws.their_banked,
            reported=ws.their_banked_reported, platform=platform,
        ))  # fmt: skip
    return tuple(checks)


MAX_LEFT_OUT_PER_DAY = 8
SMALLEST_SWING = 1.0  # points: a player who changes the total less isn't worth a line


def _days(
    slots: int, players: Sequence[WeekPlayer], projection: WeekProjection, *, notes: bool = True
) -> tuple[FactDay, ...]:
    """Per day: the games my players are expected to play, how many fit a starting slot, and
    (`notes`) who had a game but wasn't counted, and why, so a count that looks wrong can be
    checked against the league's own lineup."""
    expected: Counter[date] = Counter()
    started: Counter[date] = Counter()
    left_out: dict[date, list[FactLeftOut]] = {}
    seen: set[date] = set()

    def note(day: date, p: WeekPlayer, reason: LeftOut) -> None:
        if notes:
            entry = FactLeftOut(name=p.name, reason=reason, in_lineup=p.slot not in BENCHED)
            left_out.setdefault(day, []).append(entry)

    for p in players:
        counted = set(projection.started.get(p.player_id, ()))
        for day, dist in p.week.games:
            seen.add(day)
            if dist.play_probability <= 0:
                note(day, p, LeftOut.OUT)
                continue
            expected[day] += 1
            if day in counted:
                started[day] += 1
            elif p.slot not in BENCHED:
                note(day, p, LeftOut.OUTRANKED)
        for day in p.no_projection_days:
            seen.add(day)
            note(day, p, LeftOut.NO_PROJECTION)
    return tuple(
        FactDay(
            day=d, games=expected[d], started=started[d], slots=slots,
            left_out=tuple(
                sorted(left_out.get(d, []), key=lambda e: (not e.in_lineup, e.reason, e.name))
            )[:MAX_LEFT_OUT_PER_DAY],
        )
        for d in sorted(seen)
    )  # fmt: skip


@dataclass(frozen=True)
class WeekForecast:
    """The rest of the week as the engine projects it, for both teams."""

    mine: WeekProjection
    theirs: WeekProjection | None  # None: no opponent stored
    matchup: FactMatchup | None  # my chance to win; None in a categories league too
    totals: RunningTotals | None  # the graph (daily-lineup points leagues)
    swings: tuple[Swing, ...] = ()  # who may not play, and what it would change (ADR 0065)
    # (mine, theirs): the final points to expect 8 times in 10, around the matchup's totals
    ranges: tuple[PointRange, PointRange] | None = None


def _ranges(ws: WeeklySheet, m: FactMatchup | None) -> tuple[PointRange, PointRange] | None:
    """None without a chance to win too: some of the points so far aren't known then, so the
    totals aren't finals."""
    if m is None or m.win_probability is None or ws.opponent is None:
        return None
    lock_in = ws.rules.lineup_mode is LineupMode.LOCK_IN

    def around(points: float, sd: float, banked: float | None, team: TeamWeek) -> PointRange:
        if lock_in:  # what is settled is the locked games
            banked = sum(p.locked_points or 0.0 for p in team.active)
        low, high = likely_range(points, sd, banked)
        return PointRange(low=round(min(low, points), 1), high=round(high, 1))

    return (
        around(m.my_points, m.my_sd, m.my_banked, ws.mine),
        around(m.their_points, m.their_sd, m.their_banked, ws.opponent),
    )


def week_forecast(ws: WeeklySheet) -> WeekForecast:
    """Both teams' projected week, my chance to win and the graph. The daily run builds the main
    screen (ADR 0054) and a lock-in league's opponent card (ADR 0037) from it, and the weekly run
    its overview, so the two can't work the same week out differently. Both teams are sorted by
    player id first: database row order isn't fixed, and could decide who starts in a tie."""
    points = bool(ws.rules.scoring.weights)
    mine = _project(ws, team_by_player_id(ws.mine), points)
    theirs = (
        _project(ws, team_by_player_id(ws.opponent), points, opponent=True) if ws.opponent else None
    )
    matchup = (
        _matchup(ws, ws.opponent, mine, theirs)
        if points and theirs is not None and ws.opponent is not None
        else None
    )
    ranges = _ranges(ws, matchup)
    return WeekForecast(
        mine=mine,
        theirs=theirs,
        matchup=matchup,
        totals=_running_totals(ws, mine, theirs) if points else None,
        swings=_swings(ws, mine, theirs) if ranges is not None else (),
        ranges=ranges,
    )


def every_matchup(ws: WeeklySheet) -> list[TeamForecast]:
    """Both teams' projected totals in every matchup this week that has a chance to win, for a
    week loaded with every team. The variance is the games' alone, before any widening."""
    teams = {t.team_external_id: t for t in (ws.mine, ws.opponent, *ws.others) if t is not None}
    found = []
    for pair in ws.pairings:
        if not all(team in teams for team in pair):
            continue
        # Mine first, when it's my matchup: my untapped locks mean something else (ADR 0037).
        first, second = sorted(pair, key=lambda t: t != ws.mine.team_external_id)
        a, b = team_by_player_id(teams[first]), team_by_player_id(teams[second])
        weeks = (
            _project(ws, a, True, opponent=first != ws.mine.team_external_id),
            _project(ws, b, True, opponent=True),
        )
        view = replace(
            ws, my_banked=ws.banked_by_team.get(first), their_banked=ws.banked_by_team.get(second)
        )
        m = _matchup(view, b, *weeks)
        if m.win_probability is None:
            continue
        found += [
            TeamForecast(first, second, m.my_points, weeks[0].variance),
            TeamForecast(second, first, m.their_points, weeks[1].variance),
        ]
    return found


def _swings(
    ws: WeeklySheet, mine: WeekProjection, theirs: WeekProjection | None
) -> tuple[Swing, ...]:
    """Every player on either team with a game he may miss, with the week worked out again as if he
    plays them all and as if he plays none. Left out: anyone it changes by less than
    SMALLEST_SWING points, such as a player who wouldn't start."""
    if theirs is None or ws.opponent is None:
        return ()
    found = []
    for team, now, is_mine in ((ws.mine, mine, True), (ws.opponent, theirs, False)):
        for p in team.active:
            unsure = [g.play_probability for _, g in p.week.games if 0 < g.play_probability < 1]
            if not unsure:
                continue
            plays = _project(ws, _once_known(team, p, plays=True), True, opponent=not is_mine)
            sits = _project(ws, _once_known(team, p, plays=False), True, opponent=not is_mine)
            if abs(plays.points - sits.points) < SMALLEST_SWING:
                continue
            chances = [
                _matchup(ws, ws.opponent, *((week, theirs) if is_mine else (mine, week)))
                for week in (plays, sits)
            ]
            found.append(Swing(
                player_id=p.player_id, name=p.name, mine=is_mine,
                chance=sum(unsure) / len(unsure), games=len(unsure),
                gain=round(plays.points - sits.points, 1),
                counted=round(now.points - sits.points, 1),
                win_if_plays=chances[0].win_probability, win_if_sits=chances[1].win_probability,
            ))  # fmt: skip
    found.sort(key=lambda s: (-abs(s.gain), str(s.player_id)))
    return tuple(found)


def _once_known(team: TeamWeek, p: WeekPlayer, *, plays: bool) -> TeamWeek:
    """The team once it's known that he plays every game he may miss, or none of them."""
    games = tuple((day, settled(game, plays=plays)) for day, game in p.week.games)
    known = replace(p, week=replace(p.week, games=games))
    return team_by_player_id(
        replace(team, players=tuple(known if q is p else q for q in team.players))
    )


@dataclass(frozen=True)
class LoggedOdds:
    key: str
    call: Recommendation  # as logged: the first run's, whichever run this is
    created: bool
    forecast: WeekForecast  # with the logged call's own matchup and graph


def log_odds(
    session: Session, ws: WeeklySheet, forecast: WeekForecast, *, user: User, now: datetime
) -> LoggedOdds | None:
    """Log the chance to win under the key both runs use, or find the one already logged, and
    give back the forecast to show: the logged one, so the number shown is the number graded
    (ADR 0054). Once the next game has tipped nothing new is logged, but a call logged before it
    is still found. None: there is no logged call."""
    key, created = odds_key(ws), False
    if ws.first_tip_utc is None or ws.first_tip_utc <= now:
        row = recommendations.by_key(session, ws.league.id, key)
        if row is None:
            return None
        call = recommendations.to_domain(row)
    else:
        odds = odds_call(ws, forecast.matchup, forecast.totals, user=user, now=now)
        if odds is None:
            return None
        call, created = log_call(session, odds[1], key, now=now)
    matchup, totals = logged_forecast(call, forecast.totals)
    shown = replace(forecast, matchup=matchup, totals=totals)
    if matchup != forecast.matchup:
        # An earlier run logged other numbers: the range goes around those, and who may not play
        # was worked out from a week that isn't the one shown.
        shown = replace(shown, ranges=_ranges(ws, matchup), swings=())
    return LoggedOdds(key, call, created, shown)


def head_to_head(ws: WeeklySheet) -> FactHeadToHead | None:
    """Both teams' current starters paired by season-average rank, with each one's lock state
    this week and the same estimate the forecast uses (lock-in stage 2, ADR 0037). Gives no
    advice. None unless this is a lock-in points league with an opponent stored and starters on
    both teams."""
    if (
        ws.rules.lineup_mode is not LineupMode.LOCK_IN
        or not ws.rules.scoring.weights
        or ws.opponent is None
    ):
        return None
    mine = [p for p in ws.mine.active if p.slot not in BENCHED]
    theirs = [p for p in ws.opponent.active if p.slot not in BENCHED]
    if not mine or not theirs:
        return None
    mine_by_id = {p.player_id: p for p in mine}
    theirs_by_id = {p.player_id: p for p in theirs}

    def ranked(players: Sequence[WeekPlayer]) -> list[RankedInput]:
        return [RankedInput(p.player_id, p.name, p.season_per_game) for p in players]

    def side(
        pick: RankedInput | None, by_id: dict[UUID, WeekPlayer], *, opponent: bool
    ) -> FactHeadToHeadPlayer | None:
        return None if pick is None else _h2h_player(by_id[pick.player_id], opponent=opponent)

    pairs = pair_by_rank(ranked(mine), ranked(theirs))
    return FactHeadToHead(
        opponent=ws.opponent.name,
        rows=tuple(
            FactHeadToHeadRow(
                rank=i,
                mine=side(a, mine_by_id, opponent=False),
                theirs=side(b, theirs_by_id, opponent=True),
            )
            for i, (a, b) in enumerate(pairs, start=1)
        ),
    )


def _head_to_head_or_none(ws: WeeklySheet, league: League) -> FactHeadToHead | None:
    """The head-to-head facts for the sheet; a failure drops only them, never the league's
    overview."""
    try:
        return head_to_head(ws)
    except Exception as exc:
        kind = classify_exception(exc)
        log.warning("head_to_head_failed", platform=league.platform.value, kind=kind.value)
        return None


def _h2h_player(p: WeekPlayer, *, opponent: bool) -> FactHeadToHeadPlayer:
    expected, variance = lock_in_value(p, untold_spread=opponent)
    if p.locked_points is not None:
        status = HeadToHeadStatus.LOCKED
    elif p.played_points:
        status = HeadToHeadStatus.NOT_KNOWN if opponent else HeadToHeadStatus.NOT_LOCKED
    else:
        status = HeadToHeadStatus.NOT_PLAYED
    days: list[date | None] = list(p.played_days) or [None] * len(p.played_points)
    if len(days) != len(p.played_points):
        days = [None] * len(p.played_points)  # not lined up (hand-built): no days rather than wrong
    return FactHeadToHeadPlayer(
        player_id=p.player_id,
        name=p.name,
        slot=p.slot,
        season_average=None if p.season_per_game is None else round(p.season_per_game, 1),
        status=status,
        locked_points=p.locked_points,
        locked_day=p.locked_day if p.locked_points is not None else None,
        played=tuple(
            FactPlayedGame(day=d, points=pts) for d, pts in zip(days, p.played_points, strict=True)
        ),
        games_left=len(p.week.games),
        games_ruled_out=sum(1 for _, d in p.week.games if d.play_probability <= 0),
        games_without_projection=len(p.no_projection_days),
        expected=round(expected, 1),
        sd=round(math.sqrt(variance), 1),
    )


def _matchup(
    ws: WeeklySheet, opponent: TeamWeek, mine: WeekProjection, theirs: WeekProjection
) -> FactMatchup:
    lock_in = ws.rules.lineup_mode is LineupMode.LOCK_IN
    whole_week = ws.from_day == ws.week_start
    # A lock-in projection already covers the whole week (each starter's one game), so there is
    # nothing banked to add.
    banked = (0.0, 0.0) if whole_week or lock_in else (ws.my_banked, ws.their_banked)
    my_banked, their_banked = banked
    known = my_banked is not None and their_banked is not None
    # Final totals: points banked (our box scores x each day's lineup) plus the rest of the week.
    # The spread is the rest of the week's alone: banked points are settled.
    my_total = (my_banked or 0.0) + mine.points
    their_total = (their_banked or 0.0) + theirs.points
    untold = starters = None
    if lock_in:
        # Counted over his stored lineup: the starters the opponent card asks about.
        lineup = [p for p in opponent.active if p.slot not in BENCHED]
        starters = len(lineup)
        untold = sum(1 for p in lineup if p.played_points and p.locked_points is None)
    # The games alone make every forecast too sure of itself, so their spread is widened by how far
    # this league's finals have really landed from the projection (ADR 0070).
    my_var, their_var = (week.variance * ws.widening**2 for week in (mine, theirs))
    return FactMatchup(
        opponent=opponent.name,
        my_points=round(my_total, 1),
        my_sd=round(math.sqrt(my_var), 1),
        their_points=round(their_total, 1),
        their_sd=round(math.sqrt(their_var), 1),
        my_banked=None if whole_week or lock_in or my_banked is None else round(my_banked, 1),
        their_banked=(
            None if whole_week or lock_in or their_banked is None else round(their_banked, 1)
        ),
        win_probability=round(win_probability(my_total, my_var, their_total, their_var), 3)
        if known
        else None,
        their_untold=untold,
        their_starters=starters,
    )


def _league_week(
    session: Session,
    league: League,
    user: User,
    now: datetime,
    box_scores: Sequence[PlayerGameStatRow],
    *,
    loaded: LeagueResult | None = None,
) -> LeagueWeekly:
    ws = load_weekly(session, league, now=now, box_scores=box_scores, all_teams=True)
    # The daily run's own checks, on this run's data: a league it held gets no call here either.
    checked = preflight(session, league, loaded, ws)
    held = checked.held
    # The plan and its calls come from a copy sorted by player id, as in the daily run, so both
    # name the same move in an exact tie (ADR 0048). Everything else reads the week as loaded.
    ordered = by_player_id(ws)
    setup = stream_setup(ordered)
    points, lock_in, slots, vor = setup.points, setup.lock_in, setup.slots, setup.vor
    forecast = week_forecast(ws)
    odds = None if held else log_odds(session, ws, forecast, user=user, now=now)
    if odds is not None:
        forecast = odds.forecast
    if held:
        forecast = replace(forecast, matchup=None, totals=None)
    mine, theirs = forecast.mine, forecast.theirs
    moves = () if held else setup.moves
    fact_sheet = FactSheet(
        league_id=league.id, kind=SheetKind.WEEKLY, week=ws.week, from_day=ws.from_day,
        as_of=now, settings_version=ws.settings_version,
        projection_snapshot_ids=ws.projection_snapshot_ids, points_league=points,
        games=mine.games, startable=mine.startable,
        days=_days(len(expand_slots(slots)), ws.mine.active, mine, notes=not lock_in),
        without_games=tuple(
            FactNoGames(name=p.name, nba_team=p.nba_team)
            for p in ws.mine.active if p.team_games_this_week == 0
        ),
        matchup=forecast.matchup,
        head_to_head=None if held else _head_to_head_or_none(ws, league),
        running_totals=forecast.totals,
        banked_checks=banked_checks(ws),
        adds=(
            FactAdds(allowed=ws.adds_allowed, left=ws.adds_left)
            if ws.adds_allowed is not None and ws.adds_left is not None
            else None
        ),
        my_players=tuple(
            FactPlayer(
                player_id=p.player_id, name=p.name, nba_team=p.nba_team, slot=p.slot,
                games=len(p.week.games), started=mine.started_games(p.player_id),
                per_game=round(p.per_game, 1),
                value_over_replacement=round(vor[p.player_id], 1) if p.player_id in vor else None,
            )
            for p in sorted(ws.mine.players, key=lambda p: -p.expected)
        ),
        free_agents=tuple(
            FactPlayer(
                player_id=fa.player_id, name=fa.name, nba_team=fa.nba_team, slot="FA",
                games=len(fa.week.games), started=0, per_game=round(fa.per_game, 1),
            )
            for fa in sorted(ws.free_agents, key=lambda f: -f.expected)[:FREE_AGENTS_IN_SHEET]
        ),
        moves=fact_moves(ordered, moves),
    )  # fmt: skip
    read_models.save_fact_sheet(session, fact_sheet)
    rivals = [(ws.opponent, theirs)] if ws.opponent is not None and theirs is not None else []
    rivals += [(t, _project(ws, t, points, opponent=True)) for t in ws.others]
    read_models.replace_player_values(
        session, league.id, _player_values(ws, mine, vor, now, rivals=rivals, setup=setup)
    )

    logged = [] if odds is None else [(odds.key, odds.call)]
    new = 0 if odds is None else int(odds.created)
    if ws.first_tip_utc is not None and ws.first_tip_utc > now:
        for key, rec in stream_calls(ordered, fact_sheet.moves, user=user, now=now):
            stored, created = log_call(session, rec, key, now=now)
            logged.append((key, stored))
            new += int(created)
    report = weekly_report(
        fact_sheet,
        logged,
        user_id=user.id,
        generated_at=now,
        lock_in=lock_in,
        held=held,
        week_end=ws.week_end,
    )
    # Saved inside this league's savepoint, with its calls. A rerun keeps the first saved id, so
    # the report handed on carries the id that's actually stored.
    report = report.model_copy(update={"id": saved_reports.save(session, report)})
    gap = max((c.ours - c.reported for c in fact_sheet.banked_checks), key=abs, default=None)
    return LeagueWeekly(
        league, sheet=fact_sheet, report=report, calls=len(logged), new_calls=new,
        banked_gap=gap, period_mismatch=ws.period_mismatch, held=held,
        check_failure=checked.failure,
    )  # fmt: skip


def _player_values(
    ws: WeeklySheet,
    mine: WeekProjection,
    vor: dict[UUID, float],
    now: datetime,
    *,
    rivals: Sequence[tuple[TeamWeek, WeekProjection]],
    setup: StreamSetup,
) -> list[dict[str, object]]:
    """A row for every rostered player and every free agent the run looked at. Rivals (the
    opponent and every other team) are valued like mine: startable games from their own team's
    projected lineup, value over replacement against the same free agents (ADR 0051)."""
    rows: list[dict[str, object]] = []

    def team_rows(team: TeamWeek, projection: WeekProjection, values: dict[UUID, float]) -> None:
        for p in team.players:
            rows.append({
                "player_id": p.player_id, "as_of": now, "team_external_id": team.team_external_id,
                "slot": p.slot, "games_left": len(p.week.games),
                "startable_left": projection.started_games(p.player_id),
                "per_game": round(p.per_game, 2),
                "value_over_replacement": (
                    round(values[p.player_id], 2) if p.player_id in values else None
                ),
            })  # fmt: skip

    team_rows(ws.mine, mine, vor)
    for team, projection in rivals:
        team_rows(team, projection, setup.vor_of(team.players))
    for fa in ws.free_agents:
        rows.append({
            "player_id": fa.player_id, "as_of": now, "team_external_id": None, "slot": "FA",
            "games_left": len(fa.week.games), "startable_left": 0,
            "per_game": round(fa.per_game, 2), "value_over_replacement": None,
        })  # fmt: skip
    return rows


def weekly_summary(result: WeeklyResult, attempts: int) -> tuple[str, list[str]]:
    """What the phone hears: counts and kinds only, never names (ADR 0011)."""
    ingest_detail, problems = phone_summary(result.ingest, attempts)
    done = [lg for lg in result.leagues if lg.failure is None]
    moves = sum(len(lg.sheet.moves) for lg in done if lg.sheet)
    detail = (
        f"Weekly overview: {len(done)} of {len(result.leagues)} leagues, {moves} streaming "
        f"moves. {ingest_detail}"
    )
    ingest_failed = {lg.league.id for lg in result.ingest.leagues if lg.failure}
    failed = Counter(
        (PLATFORM_NAMES[lg.league.platform], lg.failure)
        for lg in result.leagues
        if lg.failure is not None and lg.league.id not in ingest_failed
    )
    for (platform, kind), n in sorted(failed.items(), key=lambda kv: (kv[0][0], kv[0][1].value)):
        problems.append(
            f"overview failed for {n} {platform} league{'s' if n > 1 else ''}: "
            f"{outcome(kind, attempts)}"
        )
    problems += held_problems([(lg.league, lg.held, lg.check_failure) for lg in done], attempts)
    spanning = [lg for lg in done if lg.period_mismatch]
    if spanning:
        problems.append(
            f"{len(spanning)} league{'s' if len(spanning) > 1 else ''}' matchup began "
            "before the week we expected: matchup forecast skipped"
        )
    off = [lg for lg in done if lg.banked_gap is not None and abs(lg.banked_gap) > BANKED_TOLERANCE]
    if off:
        problems.append(
            f"points banked this week differ from the platform's in {len(off)} league"
            f"{'s' if len(off) > 1 else ''} (largest gap {_largest_gap(off):.1f}):"
            " check the stored lineups and box scores (ADR 0022)"
        )
    return detail, problems


def _largest_gap(leagues: list[LeagueWeekly]) -> float:
    return max(abs(lg.banked_gap or 0.0) for lg in leagues)
