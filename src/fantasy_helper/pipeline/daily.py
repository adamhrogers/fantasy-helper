"""`fh run daily`: the morning run, engine-only until M4 adds the brain.

1. Ingest: fresh league data plus every new snapshot (box scores included).
2. For every lock-in league: load the facts, decide lock or pass for each open starter, and log
   each call in the registry before his next tip (never edited; a rerun logs nothing new).
3. For every daily-lineup points league with adds left: the engine's streaming plan for the rest
   of the week, each move logged in the registry before the next tip under the weekly overview's
   key, with the lineups it is graded against (`pipeline.stream_calls`, M4 B1, ADR 0048). The
   weekly run that follows finds those rows and adds none of its own.
   Then, for every league of any format: the rest of season adds (`pipeline.season_calls`, ADR
   0061), logged before the next tip as calls of their own, whatever this week's schedule says.
4. For every league, of any format: the "what happened" cards for last night in that league's own
   scoring (facts.daily, reports.recap): the matchup, his team, the league's standouts, pickups
   and what was expected against what wasn't. Our day totals are checked against the platform's.
5. The chance to win the matchup, logged under the weekly overview's key too
   (`pipeline.odds_calls`, ADR 0054), and each league's main screen (`pipeline.league_screen`):
   the numbers behind the cards, for the app to draw.
   One daily ReportDocument per league: lock cards or move cards first, then the recap, and the
   screen. Saved (a rerun replaces the same day's report, ADR 0026). A screen that fails is a
   warning: the report ships without it.
6. One daily FactSheet per league for the writer (pipeline.daily_sheet, ADR 0042): the recap's
   facts, the logged calls and today's scored streaming moves. Saved by its hash, so an
   unchanged rerun reuses the row. A sheet that fails is a warning: never the report's failure.

Each league runs in its own savepoints, and the calls and the recap in separate ones: a recap
that breaks never costs the lock calls or the moves (which have deadlines), and the other way
round.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import DailyFactSheet, FactAdds
from fantasy_helper.domain.holds import Hold, held_line
from fantasy_helper.domain.league import League, LineupMode
from fantasy_helper.domain.ports import Clock, SystemClock
from fantasy_helper.domain.recommendations import Action, Recommendation
from fantasy_helper.domain.reports import Card, ReportDocument
from fantasy_helper.domain.runs import FailureKind
from fantasy_helper.domain.screens import LeagueScreen, SeasonView
from fantasy_helper.domain.users import User
from fantasy_helper.engine.lock_in import decide
from fantasy_helper.engine.reconcile import Agreement
from fantasy_helper.facts.daily import DailySheet, load_daily
from fantasy_helper.facts.lock_in import LockInSheet, MissingFactsError, StarterWeek, load_lock_in
from fantasy_helper.facts.season import load_season
from fantasy_helper.facts.weekly import WeeklySheet, load_weekly
from fantasy_helper.observability.events import RunEvents
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.daily_sheet import LoggedLockCall, build_daily_sheet
from fantasy_helper.pipeline.ingest import (
    PLATFORM_NAMES,
    IngestReport,
    LeagueResult,
    phone_summary,
    run_ingest,
)
from fantasy_helper.pipeline.league_screen import ScreenParts, build_screen
from fantasy_helper.pipeline.lock_calls import dedupe_key, lock_or_pass_call
from fantasy_helper.pipeline.news import (
    NewsBudget,
    NewsResult,
    load_news,
    news_problems,
    news_summary,
)
from fantasy_helper.pipeline.preflight import held_problems, preflight
from fantasy_helper.pipeline.reconcile import LeagueCheck, reconcile
from fantasy_helper.pipeline.retry import classify_exception, outcome
from fantasy_helper.pipeline.season_calls import season_calls
from fantasy_helper.pipeline.stream_calls import fact_moves, stream_calls
from fantasy_helper.pipeline.stream_setup import by_player_id, stream_setup
from fantasy_helper.pipeline.weekly import WeekForecast, every_matchup, log_odds, week_forecast
from fantasy_helper.pipeline.what_if import can_recalculate, dump_week
from fantasy_helper.registry.calls import log_call
from fantasy_helper.reports.daily import (
    daily_report,
    lock_in_cards,
    lock_in_unavailable,
    opponent_locks_card,
)
from fantasy_helper.reports.held import held_card
from fantasy_helper.reports.moves import daily_move_cards
from fantasy_helper.reports.recap import recap_cards
from fantasy_helper.reports.season import season_cards, season_view
from fantasy_helper.storage.raw_store import RawStore
from fantasy_helper.storage.repositories import (
    league_data,
    leagues,
    nba,
    read_models,
    team_forecasts,
)
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import PlayerGameStatRow

log = get_logger(__name__)


@dataclass
class LeagueDaily:
    league: League
    report: ReportDocument | None = None
    lock_in: bool = False
    calls: int = 0
    new_calls: int = 0
    # The league's report (or its lock calls) couldn't be built: the run counts it as failed.
    failure: FailureKind | None = None
    # The recap cards couldn't be built but the report was still saved with its lock cards:
    # a warning, and a retry if a retry can fix it.
    recap_failure: FailureKind | None = None
    # The recap was skipped because the league's own facts aren't there (settings, the schedule or
    # a team marked as his). That is a gap in the data, not a failure: nothing broke, a retry
    # can't fill it, so it is a warning with what to do, never a failed or retried run.
    recap_skipped: bool = False
    recap_cards: int = 0
    # Our totals for last night and the matchup against the platform's own, both teams.
    day_check: Agreement = field(default_factory=lambda: Agreement(0, 0))
    # The writer's daily FactSheet, as stored (ADR 0042). Its failure is only ever a warning
    # (and a retry if a retry can help): the calls, cards, report and push never depend on it.
    sheet: DailyFactSheet | None = None
    sheet_failure: FailureKind | None = None
    # The weekly facts aren't there (settings, the schedule or his team): a gap, not a failure.
    sheet_skipped: bool = False
    # The engine's streaming moves, as logged (M4 B1). A failure is a warning (and a retry if a
    # retry can help): the recap and the report never depend on them.
    moves: int = 0
    new_moves: int = 0
    moves_failure: FailureKind | None = None
    # The rest of season adds, as logged (ADR 0061). A failure is a warning, as for the moves.
    season_calls: int = 0
    new_season_calls: int = 0
    season_failure: FailureKind | None = None
    # The chance to win, as logged, and the main screen (ADR 0054). Each failure is a warning (and
    # a retry if a retry can help): the calls, cards and report never depend on them.
    odds: Recommendation | None = None
    odds_failure: FailureKind | None = None
    # Every matchup's forecast, saved to learn how wide one should be (ADR 0070). Same as above.
    forecasts_failure: FailureKind | None = None
    screen_failure: FailureKind | None = None
    # The week the sheet's moves were scored from, sorted by player ID (None in lock-in leagues):
    # the AI step works out the lineups its picks are graded against from it (ADR 0052).
    week: WeeklySheet | None = None
    # Why this league's calls were held today (ADR 0057): no moves, lock calls, forecast or Claude
    # draft, and the recap still ships. A warning, never a failure.
    held: tuple[Hold, ...] = ()
    check_failure: FailureKind | None = None  # what stopped the check, or the week it reads
    projection_gaps: int = 0  # expected players in the matchup nobody projects


@dataclass
class DailyResult:
    ingest: IngestReport
    leagues: list[LeagueDaily] = field(default_factory=list)
    checks: list[LeagueCheck] = field(default_factory=list)  # box scores vs the platforms
    news: NewsResult | None = None  # a failure in it is a warning, never a reason to rerun

    @property
    def reports(self) -> list[ReportDocument]:
        return [lg.report for lg in self.leagues if lg.report is not None]

    def retryable_failures(self) -> int:
        parts = (
            [lg.failure for lg in self.ingest.leagues]
            + [lg.failure for lg in self.leagues]
            + [lg.check_failure for lg in self.leagues]
            + [lg.recap_failure for lg in self.leagues]
            + [lg.sheet_failure for lg in self.leagues]
            + [lg.moves_failure for lg in self.leagues]
            + [lg.season_failure for lg in self.leagues]
            + [lg.odds_failure for lg in self.leagues]
            + [lg.forecasts_failure for lg in self.leagues]
            + [lg.screen_failure for lg in self.leagues]
        )
        return sum(1 for f in parts if f is not None and f.retryable)


def run_daily(
    session: Session,
    client: httpx.Client,
    *,
    store: RawStore,
    user: User,
    key: bytes,
    clock: Clock | None = None,
    events: RunEvents | None = None,
    news_budget: NewsBudget | None = None,
) -> DailyResult:
    clock = clock or SystemClock()
    ingest = run_ingest(
        session, client, store=store, user=user, key=key, clock=clock, events=events
    )
    result = DailyResult(ingest=ingest)
    now = clock.now()
    box_scores: dict[int, list[PlayerGameStatRow]] = {}  # one load per season for the whole run
    try:  # a check that breaks must never stop the run (its savepoint rolls back alone)
        with session.begin_nested():
            result.checks = reconcile(session, ingest, now=now, box_scores=box_scores)
    except Exception as exc:
        log.error("reconcile_failed", error=type(exc).__name__)
    if events is not None:
        events.step("Box scores checked", check_summary(result.checks))
    user_leagues = leagues.list_for_user(session, user.id)
    result.news = load_news(
        session, client, store=store, user_leagues=user_leagues, now=now, budget=news_budget
    )
    now = clock.now()  # the news can take minutes, and a call is stamped, and checked, with this
    if events is not None:
        events.step("Player news saved", news_summary(result.news))
    failed_in_ingest = {lg.league.id: lg.failure for lg in ingest.leagues if lg.failure}
    loaded = {lg.league.id: lg for lg in ingest.leagues}
    for league in user_leagues:
        rules = league_data.latest_rules(session, league.id)
        lock_in = rules is not None and rules[1].lineup_mode is LineupMode.LOCK_IN
        if league.id in failed_in_ingest:
            result.leagues.append(
                LeagueDaily(league, lock_in=lock_in, failure=failed_in_ingest[league.id])
            )
            continue
        if rules is None:  # never loaded: ingest would have reported it
            continue
        if league.season not in box_scores:
            box_scores[league.season] = nba.box_scores(session, league.season)
        result.leagues.append(
            _league_daily(
                session,
                league,
                user,
                now,
                box_scores[league.season],
                lock_in=lock_in,
                loaded=loaded.get(league.id),
            )
        )
    if events is not None:
        locked = [lg for lg in result.leagues if lg.lock_in and lg.failure is None]
        if any(lg.lock_in for lg in result.leagues):
            events.step(
                "Lock-or-pass calls built",
                f"{sum(lg.calls for lg in locked)} calls in {len(locked)} of "
                f"{sum(lg.lock_in for lg in result.leagues)} lock-in leagues "
                f"({sum(lg.new_calls for lg in locked)} newly logged).",
            )
        if any(lg.moves or lg.moves_failure for lg in result.leagues):
            events.step("Engine moves logged", moves_summary(result.leagues))
        events.step("Recap built", recap_summary(result.leagues))
    return result


def _league_daily(
    session: Session,
    league: League,
    user: User,
    now: datetime,
    box_scores: Sequence[PlayerGameStatRow],
    *,
    lock_in: bool,
    loaded: LeagueResult | None = None,
) -> LeagueDaily:
    """One league's daily report: lock-or-pass cards (lock-in leagues), then what happened. The
    league's data is checked first, and nothing is logged from data that fails (ADR 0057)."""
    out = LeagueDaily(league, lock_in=lock_in)
    cards: list[Card] = []
    locked: _LockIn | None = None
    week = _load_week(session, league, now, box_scores)
    checked = preflight(session, league, loaded, week.sheet, week_failure=week.failure)
    out.held, out.projection_gaps = checked.held, checked.gaps
    out.check_failure = checked.failure
    if out.held:
        cards.append(held_card(out.held))
    if lock_in:
        try:
            with session.begin_nested():
                locked = _lock_in_cards(
                    session, league, user, now, box_scores, week, held=bool(out.held)
                )
            cards += locked.cards
            out.calls, out.new_calls = len(locked.calls), locked.new
        except Exception as exc:
            out.failure = classify_exception(exc)
            log.error(
                "lock_in_league_failed", platform=league.platform.value, kind=out.failure.value
            )
            cards.append(lock_in_unavailable())
    moves: list[Recommendation] = []
    forecast: WeekForecast | None = None
    ahead: WeeklySheet | None = None  # the week ahead, however the league's format loaded it
    if not lock_in:
        ahead = week.sheet
        if ahead is not None and out.held:
            forecast = _held_forecast(out, ahead)
        elif ahead is not None:
            move_cards, moves = _engine_moves(session, out, ahead, user, now)
            cards += move_cards
            forecast = _forecast(out, ahead)
            if forecast is not None:
                logged = _log_odds(session, league, ahead, forecast, user, now)
                forecast, out.odds, out.odds_failure = logged
    elif locked is not None:
        ahead, forecast = locked.weekly, locked.forecast
        out.odds, out.odds_failure = locked.odds, locked.forecast_failure
    season: SeasonView | None = None
    if week.sheet is not None and not out.held:
        _save_forecasts(session, out, week.sheet, now)
        to_lock = frozenset(
            m.player_id
            for c in ([] if locked is None else locked.calls)
            for m in c.call.claim.moves
            if m.action is Action.LOCK
        )
        season = _season_adds(session, out, week.sheet, user, now, box_scores, to_lock)
        cards += [] if season is None else season_cards(season)
    # Lock cards or move cards still make a report when the recap can't be built.
    decisions = lock_in or out.moves > 0 or out.season_calls > 0 or bool(out.held)
    sheet = None
    try:
        with session.begin_nested():
            sheet = load_daily(session, league, now=now, box_scores=box_scores)
    except MissingFactsError:
        out.recap_skipped = True
        log.warning("recap_skipped", platform=league.platform.value, reason="facts_missing")
    except Exception as exc:
        _recap_broke(out, league, classify_exception(exc), decisions)
    if sheet is not None:
        # Building the cards is our own code on facts already loaded, so a failure here is a bug
        # whatever the exception looks like (never "the source changed its format").
        try:
            recap = recap_cards(sheet)
        except Exception:
            _recap_broke(out, league, FailureKind.BUG, decisions)
        else:
            cards += recap
            out.recap_cards = len(recap)
            if sheet.matchup is not None:
                out.day_check = sheet.matchup.checked
    if out.failure is None and out.recap_failure is None and not out.held:
        # Lock-call and recap errors are already counted: no sheet then, rather than one
        # missing what broke. A held league gets none either, so Claude has nothing to write from.
        _save_sheet(session, out, now=now, recap=sheet, locked=locked, week=week)
    screen = _screen(
        out,
        ScreenParts(
            weekly=ahead,
            forecast=forecast,
            odds=out.odds,
            recap=sheet,
            locks=None if locked is None else locked.sheet,
            lock_calls=() if locked is None else locked.calls,
            moves=moves,
            season=season,
            broken=_broken(out),
        ),
    )
    saved_week = _saved_week(out, screen, ahead)
    if screen is not None and saved_week is not None:
        screen = screen.model_copy(update={"can_recalculate": True})
    if not cards or (out.failure is not None and out.recap_cards == 0 and out.season_calls == 0):
        return out  # nothing worth saving: no calls and no recap (it failed, or was skipped)
    try:
        with session.begin_nested():
            report = daily_report(
                league_id=league.id,
                user_id=user.id,
                for_date=now.astimezone(NBA_TIMEZONE).date(),
                generated_at=now,
                cards=cards,
                screen=screen,
            )
            # A rerun keeps the first saved id, so the report handed on (to the push, the run
            # summary) carries the id that's actually stored.
            out.report = report.model_copy(update={"id": saved_reports.save(session, report)})
            saved_reports.save_week(session, out.report.id, saved_week)
    except Exception as exc:
        out.failure = out.failure or classify_exception(exc)
        log.error("daily_report_not_saved", platform=league.platform.value, kind=out.failure.value)
    return out


@dataclass(frozen=True)
class _Week:
    """The week's facts for a league, loaded once: for the checks, the moves, the forecast and
    the sheet."""

    sheet: WeeklySheet | None = None
    failure: FailureKind | None = None  # the load broke
    missing: bool = False  # the league's own facts aren't there: a gap, not a failure


def _load_week(
    session: Session, league: League, now: datetime, box_scores: Sequence[PlayerGameStatRow]
) -> _Week:
    try:
        with session.begin_nested():
            return _Week(
                load_weekly(session, league, now=now, box_scores=box_scores, all_teams=True)
            )
    except MissingFactsError:
        return _Week(missing=True)
    except Exception as exc:
        # The check holds this league's calls and counts it (`check_failure`), so a retry runs.
        kind = classify_exception(exc)
        log.error("week_load_failed", platform=league.platform.value, kind=kind.value)
        return _Week(failure=kind)


def _engine_moves(
    session: Session, out: LeagueDaily, ws: WeeklySheet, user: User, now: datetime
) -> tuple[list[Card], list[Recommendation]]:
    """Log the engine's streaming plan for the rest of the week; return its cards and calls. Nothing
    when moves aren't planned here (lock-in, categories, no add limit or none left), none clear
    the minimum gain, or no game is left before which to log them. The calls are built exactly
    as the weekly run builds them, under the same keys (`pipeline.stream_calls`): whichever run
    logs a move first, the other finds its row, and every card shows the row as logged."""
    if ws.first_tip_utc is None or ws.first_tip_utc <= now:
        return [], []
    platform = out.league.platform.value
    logged: list[Recommendation] = []
    new = 0
    try:
        with session.begin_nested():
            ordered = by_player_id(ws)
            setup = stream_setup(ordered)
            for key, rec in stream_calls(
                ordered, fact_moves(ordered, setup.moves), user=user, now=now
            ):
                stored, created = log_call(session, rec, key, now=now)
                logged.append(stored)
                new += int(created)
    except Exception as exc:
        out.moves_failure = classify_exception(exc)
        log.error("engine_moves_failed", platform=platform, kind=out.moves_failure.value)
        return [], []
    out.moves, out.new_moves = len(logged), new
    adds = (
        FactAdds(allowed=ws.adds_allowed, left=ws.adds_left)
        if ws.adds_allowed is not None and ws.adds_left is not None
        else None
    )
    # Our own code on calls already logged: a failure here is a bug, and the calls stand.
    try:
        return daily_move_cards(logged, adds), logged
    except Exception:
        out.moves_failure = FailureKind.BUG
        log.error("engine_move_cards_failed", platform=platform)
        return [], logged


def _season_adds(
    session: Session,
    out: LeagueDaily,
    ws: WeeklySheet,
    user: User,
    now: datetime,
    box_scores: Sequence[PlayerGameStatRow],
    to_lock: frozenset[UUID],
) -> SeasonView | None:
    """Log the rest of season adds and return what to show (ADR 0061). None early in the season,
    with no game left this week to log them before, or when it breaks."""
    if ws.first_tip_utc is None or ws.first_tip_utc <= now:
        return None
    try:
        with session.begin_nested():
            sheet = load_season(session, ws, now=now, box_scores=box_scores, keep=to_lock)
            if sheet is None:
                return None
            results = [
                log_call(session, rec, key, now=now)
                for key, rec in season_calls(ws, sheet, user=user, now=now)
            ]
            view = season_view(sheet, [rec for rec, _ in results])
    except Exception as exc:
        out.season_failure = classify_exception(exc)
        log.error(
            "season_adds_failed",
            platform=out.league.platform.value,
            kind=out.season_failure.value,
        )
        return None
    out.season_calls = len(results)
    out.new_season_calls = sum(int(created) for _, created in results)
    return view


def _forecast(out: LeagueDaily, ws: WeeklySheet) -> WeekForecast | None:
    """The rest of the week for both teams. Our own code on facts already loaded, so a failure is
    a bug: the screen goes without the graph and the odds, and nothing else notices."""
    try:
        return week_forecast(ws)
    except Exception:
        out.odds_failure = FailureKind.BUG
        log.warning(
            "matchup_forecast_failed",
            platform=out.league.platform.value,
            kind=out.odds_failure.value,
        )
        return None


def _save_forecasts(session: Session, out: LeagueDaily, ws: WeeklySheet, now: datetime) -> None:
    """Every matchup's forecast this morning, to compare with its final later (ADR 0070). A held
    league saves none: its data is in doubt."""
    try:
        with session.begin_nested():
            team_forecasts.replace_day(
                session,
                out.league.id,
                now.astimezone(NBA_TIMEZONE).date(),
                ws.week,
                every_matchup(ws),
            )
    except Exception as exc:
        out.forecasts_failure = classify_exception(exc)
        log.error(
            "forecasts_not_saved",
            platform=out.league.platform.value,
            kind=out.forecasts_failure.value,
        )


def _held_forecast(out: LeagueDaily, ws: WeeklySheet) -> WeekForecast | None:
    """The forecast of a league whose calls are held: who fits a slot each day, which the roster
    and games left are drawn from, and no projected score or chance to win."""
    forecast = _forecast(out, ws)
    return None if forecast is None else replace(forecast, matchup=None, totals=None)


def _log_odds(
    session: Session,
    league: League,
    ws: WeeklySheet,
    forecast: WeekForecast,
    user: User,
    now: datetime,
) -> tuple[WeekForecast, Recommendation | None, FailureKind | None]:
    """Log the chance to win, or find the one logged earlier (`weekly.log_odds`): the forecast to
    show, the call as logged, and what broke. A failure drops only the call."""
    try:
        with session.begin_nested():
            logged = log_odds(session, ws, forecast, user=user, now=now)
    except Exception as exc:
        kind = classify_exception(exc)
        log.error("matchup_odds_failed", platform=league.platform.value, kind=kind.value)
        return forecast, None, kind
    if logged is None:
        return forecast, None, None
    return logged.forecast, logged.call, None


def _broken(out: LeagueDaily) -> list[str]:
    """The parts of this league's report that are missing today, for the screen's warnings."""
    lines = [held_line(out.held)] if out.held else []
    if out.recap_failure is not None or out.recap_skipped:
        lines.append("Last night couldn't be worked out today.")
    if out.moves_failure is not None:
        lines.append("The engine's moves couldn't be worked out today.")
    if out.season_failure is not None:
        lines.append("The rest of season adds couldn't be worked out today.")
    if out.odds_failure is not None:
        lines.append("The chance to win couldn't be worked out today.")
    return lines


def _screen(out: LeagueDaily, parts: ScreenParts) -> LeagueScreen | None:
    """The league's main screen, from what this run already has. No screen when the league's report
    failed: the cards say what broke. Our own code on loaded facts, so a failure is a bug."""
    if out.failure is not None:
        return None
    try:
        return build_screen(parts)
    except Exception as exc:
        out.screen_failure = FailureKind.BUG
        log.error(
            "league_screen_failed",
            platform=out.league.platform.value,
            error_type=type(exc).__name__,
        )
        return None


def _saved_week(
    out: LeagueDaily, screen: LeagueScreen | None, ws: WeeklySheet | None
) -> dict[str, Any] | None:
    """The week to recalculate from (ADR 0064). A failure is a bug that costs only the button."""
    if ws is None or not can_recalculate(screen):
        return None
    try:
        return dump_week(ws)
    except Exception as exc:
        log.error(
            "week_not_saved",
            platform=out.league.platform.value,
            error_type=type(exc).__name__,
        )
        return None


def _save_sheet(
    session: Session,
    out: LeagueDaily,
    *,
    now: datetime,
    recap: DailySheet | None,
    locked: "_LockIn | None",
    week: _Week,
) -> None:
    """Build and save the league's daily FactSheet. Today's facts are the lock-in sheet already
    loaded in a lock-in league, and the week loaded for the moves in any other. Each part fails
    on its own terms, and only into `sheet_failure` or `sheet_skipped`."""
    league = out.league
    platform = league.platform.value
    weekly: WeeklySheet | None = None
    if locked is None:
        if week.missing:
            out.sheet_skipped = True
            log.warning("daily_sheet_skipped", platform=platform, reason="facts_missing")
            return
        weekly = week.sheet
    # Our own code on facts already loaded: a failure here is a bug, as for the recap cards.
    try:
        built = build_daily_sheet(
            league=league,
            now=now,
            for_date=now.astimezone(NBA_TIMEZONE).date(),
            recap=recap,
            lock_in=None if locked is None else locked.sheet,
            calls=() if locked is None else locked.calls,
            weekly=weekly,
        )
    except Exception:
        _sheet_broke(out, FailureKind.BUG, "build")
        return
    try:
        with session.begin_nested():
            stored = read_models.save_fact_sheet(session, built)
    except Exception as exc:
        _sheet_broke(out, classify_exception(exc), "save")
        return
    out.week = None if weekly is None else by_player_id(weekly)
    # An unchanged rerun reuses the first row: hand on the id that's actually stored.
    out.sheet = built.model_copy(update={"id": stored})
    log.info(
        "daily_sheet_saved",
        platform=platform,
        tokens=built.approx_tokens(),
        bytes=built.saved_bytes(),
        status=built.move_status.value,
        moves=len(built.moves),
        sets=len(built.move_sets),
    )


def _sheet_broke(out: LeagueDaily, kind: FailureKind, step: str) -> None:
    out.sheet_failure = kind
    log.error("daily_sheet_failed", platform=out.league.platform.value, step=step, kind=kind.value)


def _recap_broke(out: LeagueDaily, league: League, kind: FailureKind, decisions: bool) -> None:
    """A recap that couldn't be built. Beside saved lock calls or moves it is a warning (and a
    retry if a retry can help); as a league's whole report it fails the league."""
    log.error("recap_failed", platform=league.platform.value, kind=kind.value)
    if decisions and out.failure is None:
        out.recap_failure = kind  # the lock or move cards still make a report
    elif out.failure is None:
        out.failure = kind  # the recap is this league's whole report


def open_decisions(starters: Sequence[StarterWeek]) -> list[StarterWeek]:
    """Starters with a game they can still lock: played, his next game not yet tipped, games
    still to come, and not already locked this week (the user taps "I locked", ADR 0034). A
    player locked in Sleeper but never tapped still gets a card: a missed decision costs points,
    a card for a locked player costs a glance."""
    return [
        s for s in starters
        if not s.window_closed and s.locked is None
        and s.latest is not None and s.latest.played and s.upcoming
    ]  # fmt: skip


@dataclass(frozen=True)
class _LockIn:
    cards: list[Card]
    sheet: LockInSheet
    calls: list[LoggedLockCall]  # as logged: a rerun hands back the first call, never a new one
    new: int  # calls logged by this run
    weekly: WeeklySheet | None = None  # the week ahead (None: it couldn't be loaded)
    forecast: WeekForecast | None = None
    odds: Recommendation | None = None  # the chance to win, as logged
    forecast_failure: FailureKind | None = None  # the forecast or its call broke


def _lock_in_cards(
    session: Session,
    league: League,
    user: User,
    now: datetime,
    box_scores: Sequence[PlayerGameStatRow],
    week: _Week,
    *,
    held: bool,
) -> _LockIn:
    """Decide and log each open lock-or-pass call; return the cards, the facts and the calls. When
    the league's calls are held, only the facts and the opponent's locks, with no forecast."""
    sheet = load_lock_in(session, league, now=now, box_scores=box_scores)
    calls: list[tuple[StarterWeek, Recommendation]] = []
    logged_calls: list[LoggedLockCall] = []
    if held:
        opponent = opponent_locks_card(sheet, None)
        return _LockIn([] if opponent is None else [opponent], sheet, [], 0, weekly=week.sheet)
    new = 0
    for starter in open_decisions(sheet.starters):
        assert starter.latest is not None  # noqa: S101 (open_decisions guarantees it)
        decision = decide(
            starter.latest.points,
            [g.distribution for g in starter.upcoming],
            seed=starter.player_id.int % 2**31,  # repeatable per player
        )
        if decision is None:
            continue
        rec = lock_or_pass_call(sheet, starter, decision, user_id=user.id, now=now)
        key = dedupe_key(starter)
        logged, created = log_call(session, rec, key, now=now)
        calls.append((starter, logged))
        logged_calls.append(LoggedLockCall(dedupe_key=key, call=logged))
        new += int(created)
    views = _weekly_views(league, week)
    forecast, odds, failure = views.forecast, None, views.failure
    if views.sheet is not None and forecast is not None:
        forecast, odds, failure = _log_odds(session, league, views.sheet, forecast, user, now)
    # The opponent card keeps this run's own chance: it says how many of his starters are untold,
    # and a tap since the call was logged changes that (ADR 0037). The screen shows the logged one.
    matchup = None if views.forecast is None else views.forecast.matchup
    return _LockIn(
        cards=lock_in_cards(sheet, calls, matchup),
        sheet=sheet,
        calls=logged_calls,
        new=new,
        weekly=views.sheet,
        forecast=forecast,
        odds=odds,
        forecast_failure=failure,
    )


@dataclass(frozen=True)
class _Views:
    sheet: WeeklySheet | None = None  # the week ahead
    forecast: WeekForecast | None = None
    failure: FailureKind | None = None  # the forecast broke


def _weekly_views(league: League, week: _Week) -> _Views:
    """The week ahead, its forecast (the opponent card's chance to win, ADR 0037, and the main
    screen's), from the week already loaded. A failure costs only the forecast, never the calls,
    the recap or the opponent card. (A week that failed to load holds the calls, so it never gets
    here.)"""
    platform = league.platform.value
    weekly = week.sheet
    if weekly is None:
        return _Views()
    forecast: WeekForecast | None = None
    failure: FailureKind | None = None
    try:
        forecast = week_forecast(weekly)
    except Exception as exc:
        failure = classify_exception(exc)
        log.warning("matchup_forecast_failed", platform=platform, kind=failure.value)
    return _Views(weekly, forecast, failure)


def check_summary(checks: list[LeagueCheck]) -> str:
    """Counts only, by platform: "ESPN season totals 155/155; Sleeper one game a week 405/417"."""
    parts = [
        f"{PLATFORM_NAMES[c.league.platform]} {c.method} {c.agreement.matched}/{c.agreement.total}"
        for c in checks
        if c.agreement.total
    ]
    return "; ".join(parts) + "." if parts else "Nothing settled to compare yet."


def moves_summary(leagues: Sequence[LeagueDaily]) -> str:
    """Counts only (ADR 0011): the engine's moves and the leagues they're in."""
    planned = [lg for lg in leagues if lg.moves]
    return (
        f"{sum(lg.moves for lg in planned)} engine moves in {len(planned)} league"
        f"{'s' if len(planned) != 1 else ''} ({sum(lg.new_moves for lg in planned)} newly logged)."
    )


def recap_summary(leagues: Sequence[LeagueDaily]) -> str:
    """Counts only (ADR 0011): cards built, and how our day totals fared against the platforms'."""
    built = [lg for lg in leagues if lg.report is not None]
    text = (
        f"{sum(lg.recap_cards for lg in leagues)} cards in {len(built)} of {len(leagues)} leagues."
    )
    checked = sum((lg.day_check for lg in leagues), Agreement(0, 0))
    if checked.total:
        text += f" Last night's totals match the platforms' own: {checked.matched}/{checked.total}."
    return text


def daily_summary(result: DailyResult, attempts: int) -> tuple[str, list[str]]:
    """What the phone hears: counts and kinds only, never names (ADR 0011)."""
    ingest_detail, problems = phone_summary(result.ingest, attempts)
    lock = [lg for lg in result.leagues if lg.lock_in]
    parts = []
    if lock:
        done = [lg for lg in lock if lg.failure is None]
        parts.append(
            f"Lock-in: {sum(lg.calls for lg in done)} calls in {len(done)} of {len(lock)} leagues."
        )
    if any(lg.moves for lg in result.leagues):
        parts.append(f"Moves: {moves_summary(result.leagues)}")
    season = sum(lg.season_calls for lg in result.leagues)
    if season:
        parts.append(f"Rest of season: {season} add{'s' if season > 1 else ''}.")
    parts.append(f"Recap: {recap_summary(result.leagues)}")
    if result.news is not None and result.news.written:
        parts.append(f"News: {news_summary(result.news)}")
    gaps = sum(lg.projection_gaps for lg in result.leagues)
    if gaps:
        parts.append(f"No projection for {gaps} player{'s' if gaps > 1 else ''} in your matchups.")
    detail = " ".join(parts) + f" {ingest_detail}"
    in_ingest = {i.league.id for i in result.ingest.leagues if i.failure}
    failed = Counter(
        (PLATFORM_NAMES[lg.league.platform], lg.failure, lg.lock_in)
        for lg in result.leagues
        if lg.failure is not None and lg.league.id not in in_ingest
    )
    for (platform, kind, was_lock_in), n in sorted(
        failed.items(), key=lambda kv: (kv[0][0], kv[0][1].value)
    ):
        what = "lock-in calls" if was_lock_in else "the daily recap"
        problems.append(
            f"{what} failed for {n} {platform} league{'s' if n > 1 else ''}: "
            f"{outcome(kind, attempts)}"
        )
    recap_failed = Counter(
        (PLATFORM_NAMES[lg.league.platform], lg.recap_failure, lg.lock_in)
        for lg in result.leagues
        if lg.recap_failure is not None
    )
    for (platform, kind, was_lock_in), n in sorted(
        recap_failed.items(), key=lambda kv: (kv[0][0], kv[0][1].value, kv[0][2])
    ):
        saved = "the lock calls" if was_lock_in else "the moves"
        problems.append(
            f"recap cards failed for {n} {platform} league{'s' if n > 1 else ''} ({saved} "
            f"are saved): {outcome(kind, attempts)}"
        )
    moves_failed = Counter(
        (PLATFORM_NAMES[lg.league.platform], lg.moves_failure)
        for lg in result.leagues
        if lg.moves_failure is not None
    )
    for (platform, kind), n in sorted(
        moves_failed.items(), key=lambda kv: (kv[0][0], kv[0][1].value)
    ):
        problems.append(
            f"the engine's moves failed for {n} {platform} league{'s' if n > 1 else ''} (the "
            f"recap is unaffected): {outcome(kind, attempts)}"
        )
    problems += news_problems(result.news)
    problems += held_problems(
        [(lg.league, lg.held, lg.check_failure) for lg in result.leagues], attempts
    )
    for part, failures in (
        ("the rest of season adds failed", [lg.season_failure for lg in result.leagues]),
        ("the matchup forecast or its call failed", [lg.odds_failure for lg in result.leagues]),
        (
            "saving every matchup's forecast failed",
            [lg.forecasts_failure for lg in result.leagues],
        ),
        ("the main screen's data failed", [lg.screen_failure for lg in result.leagues]),
    ):
        broken = Counter(
            (PLATFORM_NAMES[lg.league.platform], kind)
            for lg, kind in zip(result.leagues, failures, strict=True)
            if kind is not None
        )
        for (platform, kind), n in sorted(
            broken.items(), key=lambda kv: (kv[0][0], kv[0][1].value)
        ):
            problems.append(
                f"{part} for {n} {platform} league{'s' if n > 1 else ''} (the report is "
                f"unaffected): {outcome(kind, attempts)}"
            )
    sheet_failed = Counter(
        (PLATFORM_NAMES[lg.league.platform], lg.sheet_failure)
        for lg in result.leagues
        if lg.sheet_failure is not None
    )
    for (platform, kind), n in sorted(
        sheet_failed.items(), key=lambda kv: (kv[0][0], kv[0][1].value)
    ):
        problems.append(
            f"the writer's daily facts failed for {n} {platform} league{'s' if n > 1 else ''} "
            f"(the report is unaffected): {outcome(kind, attempts)}"
        )
    sheets_skipped = sum(1 for lg in result.leagues if lg.sheet_skipped)
    if sheets_skipped:
        problems.append(
            f"the writer's daily facts were skipped for {sheets_skipped} "
            f"league{'s' if sheets_skipped > 1 else ''}: settings, the schedule or your team "
            "aren't loaded yet (nothing to retry)"
        )
    skipped = sum(1 for lg in result.leagues if lg.recap_skipped)
    if skipped:
        problems.append(
            f"the daily recap was skipped for {skipped} league{'s' if skipped > 1 else ''}: "
            "settings, the schedule or your team aren't loaded yet (nothing to retry: check "
            "`fh league add` and that the schedule is loaded)"
        )
    off = [lg for lg in result.leagues if lg.day_check.matched < lg.day_check.total]
    if off:
        largest = max(abs(g) for lg in off for g in lg.day_check.gaps)
        problems.append(
            f"last night's totals differ from the platform's own in {len(off)} league"
            f"{'s' if len(off) > 1 else ''} (largest {largest:.1f}): check the stored lineups "
            "and box scores (ADR 0022)"
        )
    for check in result.checks:
        if not check.ok:
            a = check.agreement
            problems.append(
                f"box scores agree with {PLATFORM_NAMES[check.league.platform]} {check.method} "
                f"for only {a.matched}/{a.total} (expected {check.minimum:.0%}+): check the "
                "box scores and scoring (ADR 0022)"
            )
    return detail, problems
