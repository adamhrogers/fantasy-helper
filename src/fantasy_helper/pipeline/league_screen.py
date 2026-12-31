"""Build one league's main screen (`domain.screens.LeagueScreen`, ADR 0054) from what the daily run
has already loaded, decided and logged. No query, no model call, and no number of its own: the
projections, the chance to win, the expected games and the leans all come from the engine, and a
call's numbers come from its row in the registry, as on the cards.

Kept apart from `pipeline.daily`, which imports this module, and pure, so a failure here is a bug
in a drawing and never costs a call, a card or the report.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from uuid import UUID

from fantasy_helper.domain.facts import FactAdds, FactMatchup
from fantasy_helper.domain.league import NON_STARTING_SLOTS, LeagueRules, LineupMode
from fantasy_helper.domain.recommendations import Action, Recommendation
from fantasy_helper.domain.screens import (
    CategoryBar,
    CategoryBoard,
    DayGames,
    DayStatus,
    GamesLeft,
    LastNight,
    LeagueScreen,
    LockAdvice,
    LockBoard,
    LockGame,
    LockStarter,
    Mark,
    PlayerNight,
    RosterDay,
    RosterPlayer,
    ScreenMode,
    SeasonView,
    Standing,
    Swing,
)
from fantasy_helper.engine.recap import (
    DAY_TOLERANCE,
    SURPRISE_Z,
    TIE,
    USUAL_SPREADS,
    Performance,
    Pickup,
    expected_but_sat,
    pickups_that_did_well,
    standouts,
    surprises,
)
from fantasy_helper.engine.schedule import WeekProjection
from fantasy_helper.engine.schedule import starting_slots as expand_slots
from fantasy_helper.facts.daily import DailySheet, MatchupDay, MatchupMode
from fantasy_helper.facts.lock_in import GameScore, LockInSheet, OpponentStarter, StarterWeek
from fantasy_helper.facts.weekly import BENCHED, TeamWeek, WeeklySheet, WeekPlayer
from fantasy_helper.pipeline.daily_sheet import LoggedLockCall
from fantasy_helper.pipeline.ingest import PLATFORM_NAMES
from fantasy_helper.pipeline.stream_setup import my_values
from fantasy_helper.pipeline.weekly import WeekForecast, banked_checks
from fantasy_helper.reports.moves import engine_screen_move
from fantasy_helper.reports.recap import PICKUPS_SHOWN, STANDOUTS_SHOWN, SURPRISES_SHOWN


@dataclass(frozen=True)
class ScreenParts:
    """What the daily run has for one league. Any part can be missing; its place stays empty."""

    weekly: WeeklySheet | None = None  # the week ahead, both teams
    forecast: WeekForecast | None = None
    odds: Recommendation | None = None  # the chance to win, as logged
    recap: DailySheet | None = None  # last night
    locks: LockInSheet | None = None  # lock-in leagues
    lock_calls: Sequence[LoggedLockCall] = ()
    moves: Sequence[Recommendation] = ()  # the engine's plan, as logged and in its order
    season: SeasonView | None = None  # the rest of season adds, as logged
    broken: Sequence[str] = field(default=())  # lines about parts that failed, for the warnings


def build_screen(parts: ScreenParts) -> LeagueScreen | None:
    """None when neither the week nor the lock-in facts are there: nothing to put on a screen."""
    week = parts.weekly or parts.locks
    if week is None:
        return None
    rules = week.rules
    mode = _mode(rules)
    ws, forecast = parts.weekly, parts.forecast
    opponent = None
    if ws is not None and ws.opponent is not None:
        opponent = ws.opponent.name
    elif parts.locks is not None and parts.locks.opponent is not None:
        opponent = parts.locks.opponent.name
    ranges = None if forecast is None else forecast.ranges
    return LeagueScreen(
        mode=mode,
        week=week.week,
        week_start=week.week_start,
        week_end=week.week_end,
        opponent=opponent,
        matchup=_matchup(parts),
        odds_call_id=None if parts.odds is None else parts.odds.id,
        my_range=None if ranges is None else ranges[0],
        their_range=None if ranges is None else ranges[1],
        swings=_swings(parts),
        totals=None if forecast is None else forecast.totals,
        games_left=None if ws is None or forecast is None else _games_left(ws, forecast),
        adds=_adds(ws),
        moves=tuple(engine_screen_move(rec) for rec in parts.moves),
        season=parts.season,
        night=None if parts.recap is None else _night(parts.recap),
        roster=() if ws is None else _roster(ws, forecast),
        listed={} if ws is None else ws.listed,
        rosters_mark=None if ws is None else ws.rosters_mark,
        locks=None if parts.locks is None else _locks(parts.locks, parts.lock_calls, ws),
        categories=None if parts.recap is None else _categories(parts.recap),
        warnings=_warnings(parts),
    )


def _matchup(parts: ScreenParts) -> FactMatchup | None:
    """The projected totals, with the chance to win only when it was logged: a chance on the
    screen is always one that gets graded (ADR 0054)."""
    m = None if parts.forecast is None else parts.forecast.matchup
    if m is None or parts.odds is not None:
        return m
    return m.model_copy(update={"win_probability": None})


def _swings(parts: ScreenParts) -> tuple[Swing, ...]:
    """Who may not play, with the chances to win only where the screen shows one (`_matchup`)."""
    swings = () if parts.forecast is None else parts.forecast.swings
    if parts.odds is not None:
        return swings
    no_chance = {"win_if_plays": None, "win_if_sits": None}
    return tuple(s.model_copy(update=no_chance) for s in swings)


def _mode(rules: LeagueRules) -> ScreenMode:
    if rules.lineup_mode is LineupMode.LOCK_IN:
        return ScreenMode.LOCK_IN
    return ScreenMode.POINTS if rules.scoring.weights else ScreenMode.CATEGORIES


def _adds(ws: WeeklySheet | None) -> FactAdds | None:
    if ws is None or ws.adds_allowed is None or ws.adds_left is None:
        return None
    return FactAdds(allowed=ws.adds_allowed, left=ws.adds_left)


# ----------------------------------------------------------------------- the week ahead


def _playing(p: WeekPlayer) -> list[date]:
    """The days he is expected to play."""
    return [day for day, dist in p.week.games if dist.play_probability > 0]


def _per_day(
    team: TeamWeek, projection: WeekProjection, lock_in: bool
) -> tuple[Counter[date], Counter[date]]:
    """(games that fit a starting slot, games left over) by day."""
    fits: Counter[date] = Counter()
    over: Counter[date] = Counter()
    for p in team.active:
        if lock_in:
            if p.slot not in BENCHED and p.locked_points is None:
                fits.update(_playing(p))
            continue
        started = set(projection.started.get(p.player_id, ()))
        for day in _playing(p):
            (fits if day in started else over)[day] += 1
    return fits, over


def _games_left(ws: WeeklySheet, forecast: WeekForecast) -> GamesLeft:
    lock_in = ws.rules.lineup_mode is LineupMode.LOCK_IN
    mine, my_over = _per_day(ws.mine, forecast.mine, lock_in)
    theirs: Counter[date] | None = None
    their_over: Counter[date] = Counter()
    if ws.opponent is not None and forecast.theirs is not None:
        theirs, their_over = _per_day(ws.opponent, forecast.theirs, lock_in)
    days = [
        date.fromordinal(n) for n in range(ws.from_day.toordinal(), ws.week_end.toordinal() + 1)
    ]
    return GamesLeft(
        slots=len(expand_slots(ws.rules.roster_slots)),
        days=tuple(
            DayGames(
                day=day,
                mine=mine[day],
                my_bench=my_over[day],
                theirs=None if theirs is None else theirs[day],
                their_bench=None if theirs is None else their_over[day],
            )
            for day in days
        ),
        mine=mine.total(),
        theirs=None if theirs is None else theirs.total(),
    )


def _roster(ws: WeeklySheet, forecast: WeekForecast | None) -> tuple[RosterPlayer, ...]:
    lock_in = ws.rules.lineup_mode is LineupMode.LOCK_IN
    # Lock-in weeks are decided a game at a time, so a season value over a free agent says little.
    over = {} if lock_in else my_values(ws)[0]

    def known(p: WeekPlayer) -> bool:
        # Too few games for a season average and nothing expected this week (hurt, say): his value
        # isn't known, and counting him as worth 0 would rank a star below any free agent.
        return p.season_per_game is not None or p.expected > 0

    def days(p: WeekPlayer) -> tuple[RosterDay, ...]:
        started = set(() if forecast is None else forecast.mine.started.get(p.player_id, ()))
        found = {day: DayStatus.NO_PROJECTION for day in p.no_projection_days}
        for day, dist in p.week.games:
            starts = p.slot not in BENCHED if lock_in else day in started
            if dist.play_probability <= 0:
                found[day] = DayStatus.OUT
            else:
                found[day] = DayStatus.STARTS if starts else DayStatus.BENCH
        return tuple(RosterDay(day=day, status=found[day]) for day in sorted(found))

    return tuple(
        RosterPlayer(
            player_id=p.player_id,
            name=p.name,
            nba_team=p.nba_team,
            slot=p.slot,
            days=days(p),
            over_replacement=(
                round(over[p.player_id], 1) if p.player_id in over and known(p) else None
            ),
        )
        for p in sorted(ws.mine.players, key=lambda p: (p.slot in BENCHED, -p.expected, p.name))
    )


# ----------------------------------------------------------------------- last night


def _night(sheet: DailySheet) -> LastNight:
    m = sheet.matchup
    if sheet.games == 0:
        return LastNight(day=sheet.game_day, games=0)

    def show(performances: Iterable[Performance]) -> tuple[PlayerNight, ...]:
        return tuple(_player_night(sheet, p) for p in performances)

    better, worse = surprises(
        sheet.performances, SURPRISES_SHOWN, min_z=SURPRISE_Z, good_line=sheet.good_line
    )
    pickups = pickups_that_did_well(sheet.pickups, sheet.good_line, PICKUPS_SHOWN)
    return LastNight(
        day=sheet.game_day,
        games=sheet.games,
        opponent=None if m is None else m.them.name,
        lineups_known=sheet.lineup_known,
        my_points=None if m is None else _round(m.me.day_points),
        their_points=None if m is None else _round(m.them.day_points),
        mine=show(sheet.mine),
        theirs=show(p for p in sheet.performances if m is not None and p.owner == m.them.team),
        top=show(standouts(sheet.performances, STANDOUTS_SHOWN)),
        pickups=tuple(_pickup_night(sheet, pick) for pick in pickups),
        better=show(better),
        worse=show(worse),
        sat_out=show(expected_but_sat(sheet.performances)[:SURPRISES_SHOWN]),
    )


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


def _team(sheet: DailySheet, team: str) -> str:
    return sheet.team_names.get(team, f"team {team}").strip()


def _player_night(sheet: DailySheet, p: Performance) -> PlayerNight:
    usual = p.usual_range
    mark = None
    if usual is not None and p.usual_z is not None:
        # From the unrounded gap, so a night listed as a surprise is always marked as one.
        above, below = p.usual_z >= USUAL_SPREADS, p.usual_z <= -USUAL_SPREADS
        mark = Mark.ABOVE if above else Mark.BELOW if below else Mark.NORMAL
    return PlayerNight(
        player_id=p.player_id,
        name=p.name,
        nba_team=p.nba_team,
        owner=None if p.owner is None else _team(sheet, p.owner),
        slot=p.slot,
        started=None if p.slot is None else p.slot not in NON_STARTING_SLOTS,
        value=round(p.value, 2) if p.played else None,
        expected=_round(p.expected.mean) if p.expected and p.expected_to_play else None,
        usual=None if usual is None or p.typical is None else round(p.typical.mean, 2),
        low=None if usual is None else round(usual[0], 2),
        high=None if usual is None else round(usual[1], 2),
        mark=mark,
        line={str(k): round(v, 2) for k, v in p.line.items() if v},
    )


def _pickup_night(sheet: DailySheet, pick: Pickup) -> PlayerNight:
    return _player_night(sheet, pick.performance).model_copy(
        update={
            "added_by": _team(sheet, pick.team),
            "added_on": date.fromisoformat(pick.added_day),
        }
    )


# ----------------------------------------------------------------------- categories


def _categories(sheet: DailySheet) -> CategoryBoard | None:
    m = sheet.standings
    if m is None or m.mode is not MatchupMode.CATEGORIES:
        return None
    mine, theirs = m.me.week_categories, m.them.week_categories
    if mine is None or theirs is None:
        return None  # a day's lineup is missing: the week's totals can't be counted
    bars = []
    for cat in sheet.rules.scoring.categories:
        a, b = mine[cat.name], theirs[cat.name]
        if abs(a - b) <= TIE:
            standing = Standing.TIED
        else:
            ahead = (a > b) == cat.higher_is_better
            standing = Standing.WINNING if ahead else Standing.LOSING
        ratio = cat.ratio_of is not None
        bars.append(
            CategoryBar(
                name=cat.name,
                mine=round(a, 4 if ratio else 2),
                theirs=round(b, 4 if ratio else 2),
                ratio=ratio,
                higher_is_better=cat.higher_is_better,
                standing=standing,
                lean=round(m.leans[cat.name], 3),
            )
        )
    return CategoryBoard(
        week=m.week,
        through=sheet.game_day,
        final=m.final,
        opponent=m.them.name,
        bars=tuple(bars),
    )


# ----------------------------------------------------------------------- locks


def _locks(
    sheet: LockInSheet, calls: Sequence[LoggedLockCall], ws: WeeklySheet | None
) -> LockBoard:
    advice = {c.call.claim.moves[0].player_id: _advice(c.call) for c in calls}
    ahead: dict[UUID, tuple[date, ...]] = {}
    if ws is not None:
        for team in (ws.mine, ws.opponent):
            if team is not None:
                ahead |= {p.player_id: tuple(_playing(p)) for p in team.players}

    def mine(s: StarterWeek) -> LockStarter:
        played = [g for g in (*s.earlier, s.latest) if g is not None and g.played]
        lockable = (
            s.latest.game_id
            if s.latest is not None and s.latest.played and s.locked is None and not s.window_closed
            else None
        )
        upcoming = tuple(g.game_date for g in s.upcoming if g.distribution.play_probability > 0)
        return LockStarter(
            player_id=s.player_id,
            name=s.name,
            slot=s.slot,
            games=_games(played),
            locked_game_id=None if s.locked is None else s.locked.game_id,
            lockable_game_id=lockable,
            advice=advice.get(s.player_id),
            days_left=ahead.get(s.player_id, upcoming),
        )

    def their(s: OpponentStarter) -> LockStarter:
        return LockStarter(
            player_id=s.player_id,
            name=s.name,
            slot=s.slot,
            games=_games(s.games),
            locked_game_id=None if s.locked is None else s.locked.game_id,
            days_left=ahead.get(s.player_id, ()),
        )

    return LockBoard(
        mine=tuple(mine(s) for s in sheet.starters),
        theirs=() if sheet.opponent is None else tuple(their(s) for s in sheet.opponent.starters),
    )


def _games(games: Sequence[GameScore]) -> tuple[LockGame, ...]:
    return tuple(
        LockGame(game_id=g.game_id, day=g.game_date, points=round(g.points, 2)) for g in games
    )


def _advice(call: Recommendation) -> LockAdvice:
    return LockAdvice.model_validate(
        {
            "recommendation_id": call.id,
            "lock": call.claim.moves[0].action is Action.LOCK,
            "score": call.detail["score"],
            "waiting": call.detail["value_of_waiting"],
            "near_tie": call.detail["near_tie"],
            "ahead": call.confidence,
            "decide_by": call.first_tip_utc,
        }
    )


# ----------------------------------------------------------------------- warnings


def _warnings(parts: ScreenParts) -> tuple[str, ...]:
    """What to treat with care today, one short line each. Nothing to say is the usual case."""
    lines = list(parts.broken)
    recap, ws = parts.recap, parts.weekly
    m = None if recap is None else recap.standings
    if recap is not None and recap.games > 0 and not recap.lineup_known:
        lines.append("Last night's lineups weren't saved, so no team's night is shown.")
    if recap is not None and m is not None and m.checked.matched < m.checked.total:
        lines.append(_mismatch(m, PLATFORM_NAMES[recap.league.platform]))
    elif ws is not None and any(
        abs(c.ours - c.reported) > DAY_TOLERANCE for c in banked_checks(ws)
    ):
        platform = PLATFORM_NAMES[ws.league.platform]
        lines.append(f"Our points so far don't match {platform}'s, so treat them with care.")
    if ws is not None and ws.period_mismatch:
        lines.append("This matchup's dates don't match ESPN's, so there is no chance to win yet.")
    matchup = None if parts.forecast is None else parts.forecast.matchup
    if ws is not None and matchup is not None and matchup.win_probability is None:
        # The score so far is only counted day by day (`facts.weekly`), so a league that sets one
        # lineup a week never has it mid-week, however many lineups are stored.
        lines.append(
            "A day's lineup is missing, so the score so far isn't known."
            if ws.rules.lineup_mode is LineupMode.DAILY
            else "The score so far isn't counted for weekly lineups yet, so no chance to win."
        )
    return tuple(lines)


def _mismatch(m: MatchupDay, platform: str) -> str:
    if m.mode is MatchupMode.LOCK_IN:
        return (
            f"Our count of week {m.week} doesn't match {platform}'s. A lock may not be tapped, or "
            "an unlocked player sat out his team's last game."
        )
    return f"Our totals don't match {platform}'s, so treat them with care."
