"""Work a league's numbers out again when something changed since the morning (ADR 0073).

A change is news about a player on either team of the matchup, or about one the morning suggested
adding; a move into or out of a starting slot; or a player added or dropped. Everyone else's status
only changes his label in the app.

The numbers come from the morning's own code, on the rosters and news as they are now. Only the
report's screen and its saved week are replaced. The cards, last night and Claude's words stay the
morning's, and so do the calls: a suggestion that is new is logged as a new one, and graded apart.
All of a league is updated or none of it, so a failure leaves the last numbers and the next check
tries again.
"""

from collections.abc import Callable, Sequence, Set
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.holds import Hold
from fantasy_helper.domain.league import League, LineupMode
from fantasy_helper.domain.player import IdSource
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.recommendations import (
    LIVE_SETUP,
    Action,
    Producer,
    Recommendation,
    ai_key,
)
from fantasy_helper.domain.records import PlayerKey, RosterEntryRecord
from fantasy_helper.domain.reports import ReportDocument
from fantasy_helper.domain.screens import (
    LeagueScreen,
    LiveChange,
    LiveKind,
    LiveUpdate,
    LockBoard,
    MoveSource,
    ScreenMove,
    SeasonView,
)
from fantasy_helper.domain.users import User
from fantasy_helper.engine.lock_in import decide
from fantasy_helper.facts.availability import SITTING, GameNews, listings
from fantasy_helper.facts.lock_in import LockInSheet, load_lock_in
from fantasy_helper.facts.season import load_season
from fantasy_helper.facts.weekly import BENCHED, IR, WeeklySheet, load_weekly, rosters_mark
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.daily import open_decisions
from fantasy_helper.pipeline.daily_sheet import LoggedLockCall
from fantasy_helper.pipeline.league_screen import ScreenParts, build_screen
from fantasy_helper.pipeline.lock_calls import dedupe_key, lock_or_pass_call
from fantasy_helper.pipeline.preflight import preflight
from fantasy_helper.pipeline.season_calls import season_calls
from fantasy_helper.pipeline.stream_calls import fact_moves, stream_calls
from fantasy_helper.pipeline.stream_setup import by_player_id, stream_setup
from fantasy_helper.pipeline.tip_lineups import NEAR_TIP
from fantasy_helper.pipeline.weekly import week_forecast
from fantasy_helper.pipeline.what_if import can_recalculate, dump_week
from fantasy_helper.registry.calls import log_call
from fantasy_helper.reports.held import HELD_ID
from fantasy_helper.reports.season import season_view
from fantasy_helper.storage.repositories import (
    league_data,
    nba,
    players,
    recommendations,
)
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import PlayerGameStatRow

log = get_logger(__name__)
LIVE_PRODUCER = Producer(agent_setup=LIVE_SETUP, models=(), prompt_version="live-v1")

Roster = list[tuple[RosterEntryRecord, UUID]]
Spot = tuple[str, str]  # (team, slot)


class LeagueHeldError(Exception):
    """The league's data fails the morning's own check (ADR 0057): its numbers stay as they are."""

    def __init__(self, held: Sequence[Hold]) -> None:
        super().__init__("; ".join(h.why for h in held))


@dataclass(frozen=True)
class Now:
    """What this check knows, for every league."""

    at: datetime
    news: GameNews
    box_scores: Callable[[int], Sequence[PlayerGameStatRow]]  # a season's, loaded when needed

    @property
    def today(self) -> date:
        return self.at.astimezone(NBA_TIMEZONE).date()


@dataclass(frozen=True)
class Changes:
    lines: tuple[LiveChange, ...]  # what the app shows, and the numbers follow
    ruled_out: dict[UUID, tuple[date, ...]]  # of both teams' players
    labels: dict[UUID, InjuryStatus]  # everyone listed now
    counts: bool  # the numbers may differ, not only the labels


def can_update(session: Session, league: League, report: ReportDocument, at: datetime) -> bool:
    """Only today's report, with a screen and its calls not on hold, while a game is still to start
    in its week."""
    screen, today = report.screen, at.astimezone(NBA_TIMEZONE).date()
    if screen is None or league.my_team_external_id is None or report.for_date != today:
        return False
    if any(card.id == HELD_ID for card in report.cards) or today > screen.week_end:
        return False
    first = max(today, screen.week_start)
    games = nba.games_between(session, league.season, first, screen.week_end)
    return any(tip > at for _, tip, *_ in games)


def update_league(
    session: Session,
    league: League,
    user: User,
    report: ReportDocument,
    roster: Roster | None,
    now: Now,
    *,
    load_adds: Callable[[], None],
    last_seen: datetime | None = None,
) -> bool:
    """True when the league's numbers were worked out again. `roster` is every team's as it is now;
    None keeps the one stored. `load_adds` loads this week's adds, which only my own change.
    `last_seen` is when a check last had this league's rosters."""
    screen = report.screen
    if screen is None:
        return False
    me = league.my_team_external_id or ""
    stored = league_data.latest_rosters(session, league.id)
    # Another run stored newer rosters since, or Claude's words were saved over an update.
    behind = screen.rosters_mark is not None and screen.rosters_mark != rosters_mark(stored)
    before = _spots(stored)
    after = before
    if roster is not None:
        roster = _as_started(session, league, roster, before, now, last_seen)
        after = _spots([(e.team_external_id, pid, e.slot) for e, pid in roster])
        if after != before:
            league_data.replace_roster(session, league.id, now.today, roster)
    if behind:
        before = _as_shown(screen, before, me)
    mark = rosters_mark([(team, pid, slot) for pid, (team, slot) in after.items()])
    found = _changes(session, league, screen, before, after, now)
    if not found.counts and not behind:
        if (found.labels, mark) != (screen.listed, screen.rosters_mark):
            noted = screen.model_copy(update={"listed": found.labels, "rosters_mark": mark})
            saved_reports.update_screen(session, report.id, noted)
        return False
    if any(c.kind is LiveKind.ADDED and c.mine for c in found.lines):
        load_adds()
    added = {c.player_id for c in found.lines if c.kind is LiveKind.ADDED}
    joined_late = set(_begun(session, league, added, now, last_seen))
    if screen.live is not None:
        joined_late |= set(screen.live.joined_late) & set(after)
    fresh, week = _work_out(session, league, user, screen, now, joined_late)
    shown = _merge(screen, fresh, found, after, me, joined_late, now)
    saved_week = dump_week(week) if can_recalculate(shown) else None
    shown = shown.model_copy(update={"can_recalculate": saved_week is not None})
    if all(c.kind is LiveKind.RULED_OUT for c in found.lines) and _same_numbers(screen, shown):
        # The report confirmed what the numbers already counted: note it, and say nothing.
        quiet = LiveUpdate(
            at=now.at if screen.live is None else screen.live.at,
            changes=() if screen.live is None else screen.live.changes,
            ruled_out=found.ruled_out,
            joined_late=tuple(sorted(joined_late)),
        )
        noted = screen.model_copy(
            update={"listed": found.labels, "rosters_mark": mark, "live": quiet}
        )
        saved_reports.update_screen(session, report.id, noted)
        return False
    saved_reports.update_screen(session, report.id, shown)
    saved_reports.save_week(session, report.id, saved_week)
    log.info("league_updated", platform=league.platform.value, changes=len(found.lines))
    return True


# ------------------------------------------------------------------------------- what changed


def _spots(rosters: Sequence[tuple[str, UUID, str]]) -> dict[UUID, Spot]:
    return {pid: (team, slot) for team, pid, slot in rosters}


def _as_shown(screen: LeagueScreen, stored: dict[UUID, Spot], me: str) -> dict[UUID, Spot]:
    """The stored rosters with my team as the screen has it, so its moves are told as changes."""
    shown = {p.player_id for p in screen.roster}
    others = {pid: spot for pid, spot in stored.items() if spot[0] != me or pid in shown}
    return {pid: (me, "BENCH") for pid in shown} | others


def _begun(
    session: Session,
    league: League,
    player_ids: Set[UUID],
    now: Now,
    last_seen: datetime | None,
) -> set[UUID]:
    """Which of these players' games today began too long ago for a move seen now to count in them:
    a check already saw the lineup after the start, or it was over half an hour ago (ADR 0072)."""
    if not player_ids:
        return set()
    games = nba.games_between(session, league.season, now.today, now.today)
    begun = {
        team
        for _, tip, _, *teams in games
        for team in teams
        if (last_seen is not None and tip <= last_seen) or tip + NEAR_TIP < now.at
    }
    teams = players.names_and_teams(session, sorted(player_ids))
    return {pid for pid, (_, team) in teams.items() if team in begun}


def _as_started(
    session: Session,
    league: League,
    roster: Roster,
    before: dict[UUID, Spot],
    now: Now,
    last_seen: datetime | None,
) -> Roster:
    """The rosters, with a player who started today's game where he was at its start: benching or
    dropping him later doesn't take its points away. The same for one started too late. Tomorrow's
    report has him where he is."""
    spots = {pid: (e.team_external_id, e.slot) for e, pid in roster}
    moved = {
        pid
        for pid, spot in before.items()
        if spots.get(pid) != spot
        and (spot[1] not in BENCHED or (pid in spots and spots[pid][0] == spot[0]))
    }
    begun = _begun(session, league, moved, now, last_seen)
    kept = []
    for entry, pid in roster:
        if pid in begun:
            team, slot = before[pid]
            entry = entry.model_copy(update={"team_external_id": team, "slot": slot})
        kept.append((entry, pid))
    source = IdSource(league.platform.value)
    gone = sorted(begun - set(spots))
    for pid, external_id in players.external_ids(session, gone, source.value).items():
        team, slot = before[pid]
        key = PlayerKey(source=source, external_id=external_id)
        kept.append((RosterEntryRecord(team_external_id=team, player=key, slot=slot), pid))
    return kept


def _changes(
    session: Session,
    league: League,
    screen: LeagueScreen,
    before: dict[UUID, Spot],
    after: dict[UUID, Spot],
    now: Now,
) -> Changes:
    me = league.my_team_external_id or ""
    them = league_data.opponent(session, league.id, screen.week, me)
    sides = {me: True} | ({} if them is None else {them: False})
    rules = league_data.latest_rules(session, league.id)
    lock_in = rules is not None and rules[1].lineup_mode is LineupMode.LOCK_IN

    suggested = {m.add.player_id for m in screen.moves}
    suggested |= set() if screen.season is None else {m.add.player_id for m in screen.season.moves}
    suggested |= set() if screen.agent is None else {screen.agent.pick.player_id}
    in_matchup = {pid for pid, (team, _) in after.items() if team in sides}
    watched = {*before, *after, *suggested, *screen.listed}

    kinds: list[tuple[UUID, LiveKind, bool | None]] = []

    def side(pid: UUID) -> bool | None:
        spot = after.get(pid) or before.get(pid)
        return None if spot is None else sides.get(spot[0])

    listed = listings(session, watched, news=now.news)
    for pid in sorted(in_matchup | suggested):
        was, now_is = screen.listed.get(pid), listed.get(pid)
        if was != now_is:
            kinds.append((pid, _status_kind(now_is), side(pid)))

    ruled_out = {
        pid: days
        for pid in sorted(in_matchup)
        if after[pid][1] != IR
        and (
            days := tuple(
                sorted(d for d in now.news.games.get(pid, {}) if now.news.chance(pid, d) == 0)
            )
        )
    }
    counted = {} if screen.live is None else screen.live.ruled_out
    noted = {pid for pid, *_ in kinds}
    settled = {pid for pid in in_matchup if ruled_out.get(pid) != counted.get(pid)}
    kinds += [
        (pid, LiveKind.RULED_OUT, side(pid)) for pid in sorted(settled - noted) if pid in ruled_out
    ]

    for pid in sorted({*before, *after}):
        old, new = before.get(pid), after.get(pid)
        kinds += _moved(pid, old, new, sides, suggested, lock_in=lock_in)

    names = players.names_and_teams(session, sorted({pid for pid, *_ in kinds}))
    lines = tuple(
        LiveChange(player_id=pid, name=names[pid][0], kind=kind, mine=mine, at=now.at)
        for pid, kind, mine in kinds
        if pid in names
    )
    return Changes(lines, ruled_out, listed, counts=bool(lines or settled))


def _status_kind(status: InjuryStatus | None) -> LiveKind:
    if status is None or status is InjuryStatus.ACTIVE:
        return LiveKind.ACTIVE
    return LiveKind.OUT if status.value in SITTING else LiveKind.DAY_TO_DAY


def _moved(
    pid: UUID,
    old: Spot | None,
    new: Spot | None,
    sides: dict[str, bool],
    suggested: set[UUID],
    *,
    lock_in: bool,
) -> list[tuple[UUID, LiveKind, bool | None]]:
    """What a roster move means for this matchup. An opponent's bench only matters where his
    lineup counts as it's set: in a daily league the forecast fills his slots itself."""
    if old == new:
        return []
    old_side = None if old is None else sides.get(old[0])
    new_side = None if new is None else sides.get(new[0])
    if (old and old[0]) != (new and new[0]):
        found: list[tuple[UUID, LiveKind, bool | None]] = []
        if old_side is not None:
            found.append((pid, LiveKind.DROPPED, old_side))
        elif new is None:  # another team dropped him: he can be added now
            found.append((pid, LiveKind.DROPPED, None))
        if new_side is not None:
            found.append((pid, LiveKind.ADDED, new_side))
        elif pid in suggested:  # someone else got to him first
            found.append((pid, LiveKind.ADDED, None))
        return found
    if new_side is None or old is None or new is None:
        return []
    if new[1] == IR:
        return [(pid, LiveKind.RESERVE, new_side)]
    if (old[1] in BENCHED) == (new[1] in BENCHED) and old[1] != IR:
        return []  # from one starting slot to another
    if not new_side and not lock_in and old[1] != IR:
        return []
    return [(pid, LiveKind.BENCHED if new[1] in BENCHED else LiveKind.STARTED, new_side)]


# ------------------------------------------------------------------------------- the numbers


def _work_out(
    session: Session,
    league: League,
    user: User,
    morning: LeagueScreen,
    now: Now,
    joined_late: Set[UUID],
) -> tuple[LeagueScreen, WeeklySheet]:
    box_scores = now.box_scores(league.season)
    ws = load_weekly(
        session, league, now=now.at, box_scores=box_scores, news=now.news, joined_late=joined_late
    )
    checked = preflight(session, league, None, ws)
    if checked.held:
        raise LeagueHeldError(checked.held)
    locks: LockInSheet | None = None
    lock_calls: list[LoggedLockCall] = []
    moves: list[Recommendation] = []
    if ws.rules.lineup_mode is LineupMode.LOCK_IN:
        locks = load_lock_in(session, league, now=now.at, box_scores=box_scores, news=now.news)
        lock_calls = _lock_calls(session, locks, user, now)
    else:
        ordered = by_player_id(ws)
        plan = stream_calls(
            ordered, fact_moves(ordered, stream_setup(ordered).moves), user=user, now=now.at
        )
        moves = [_logged(session, key, rec, now) for key, rec in plan]
    # The chance to win isn't a suggestion: like one recalculated on request (ADR 0064) it's shown
    # and not logged. The morning's is the one that's graded, and without it none is shown.
    odds = None
    if morning.odds_call_id is not None:
        odds = recommendations.by_id(session, morning.odds_call_id)
    fresh = build_screen(
        ScreenParts(
            weekly=ws,
            forecast=week_forecast(ws),
            odds=odds,
            locks=locks,
            lock_calls=lock_calls,
            moves=moves,
            season=_season(session, ws, user, lock_calls, box_scores, now),
        )
    )
    assert fresh is not None  # noqa: S101 (there is a week)
    return fresh, ws


def _logged(session: Session, key: str, rec: Recommendation, now: Now) -> Recommendation:
    """The call as the registry has it: the engine's, when it already made this one, so its numbers
    are the ones that get graded. A new one is logged under its own producer."""
    earlier = recommendations.by_key(session, rec.league_id, key)
    if earlier is not None:
        call = recommendations.to_domain(earlier)
        if call.claim.moves == rec.claim.moves:
            return call
    live = rec.model_copy(update={"producer": LIVE_PRODUCER})
    return log_call(session, live, ai_key(LIVE_SETUP, now.today, key), now=now.at)[0]


def _lock_calls(session: Session, sheet: LockInSheet, user: User, now: Now) -> list[LoggedLockCall]:
    calls = []
    for starter in open_decisions(sheet.starters):
        assert starter.latest is not None  # noqa: S101 (open_decisions guarantees it)
        decision = decide(
            starter.latest.points,
            [g.distribution for g in starter.upcoming],
            seed=starter.player_id.int % 2**31,  # as the morning's
        )
        if decision is None:
            continue
        rec = lock_or_pass_call(sheet, starter, decision, user_id=user.id, now=now.at)
        key = dedupe_key(starter)
        call = _logged(session, key, rec, now)
        if call.claim.moves == rec.claim.moves:  # else it changed twice today: say nothing
            calls.append(LoggedLockCall(dedupe_key=key, call=call))
    return calls


def _season(
    session: Session,
    ws: WeeklySheet,
    user: User,
    lock_calls: Sequence[LoggedLockCall],
    box_scores: Sequence[PlayerGameStatRow],
    now: Now,
) -> SeasonView | None:
    to_lock = frozenset(
        m.player_id for c in lock_calls for m in c.call.claim.moves if m.action is Action.LOCK
    )
    sheet = load_season(session, ws, now=now.at, box_scores=box_scores, keep=to_lock, news=now.news)
    if sheet is None:
        return None
    calls = season_calls(ws, sheet, user=user, now=now.at)
    return season_view(sheet, [_logged(session, key, rec, now) for key, rec in calls])


# ------------------------------------------------------------------------------- the screen


def _merge(
    old: LeagueScreen,
    fresh: LeagueScreen,
    found: Changes,
    rosters: dict[UUID, Spot],
    me: str,
    joined_late: Set[UUID],
    now: Now,
) -> LeagueScreen:
    """The new numbers, with what only the morning worked out: last night, the categories so far,
    the warnings about both, and Claude's words. A pick of Claude's stays while it can be made."""

    def open_to_add(pid: UUID) -> bool:
        status = found.labels.get(pid)
        return pid not in rosters and (status is None or status.value not in SITTING)

    def stands(move: ScreenMove) -> bool:
        spot = rosters.get(move.drop.player_id)
        return open_to_add(move.add.player_id) and spot is not None and spot[0] == me

    claudes = [m for m in old.moves if m.source is MoveSource.CLAUDE and stands(m)]
    said = {(m.add.player_id, m.drop.player_id) for m in claudes}
    engines = [m for m in fresh.moves if (m.add.player_id, m.drop.player_id) not in said]
    agent = old.agent
    if agent is not None and not open_to_add(agent.pick.player_id):
        agent = None
    earlier = () if old.live is None else old.live.changes
    return fresh.model_copy(
        update={
            "moves": (*claudes, *engines),
            "agent": agent,
            "night": old.night,
            "categories": old.categories,
            "warnings": old.warnings,
            "summary": old.summary,
            "recap": old.recap,
            # What was just suggested may be listed too, and `found` was worked out before it was.
            "listed": fresh.listed | found.labels,
            "locks": _with_words(fresh.locks, old.locks),
            "live": LiveUpdate(
                at=now.at,
                changes=(*found.lines, *_still_news(earlier, found.lines)),
                ruled_out=found.ruled_out,
                joined_late=tuple(sorted(joined_late)),
            ),
        }
    )


def _same_numbers(one: LeagueScreen, other: LeagueScreen) -> bool:
    apart: dict[str, object] = {"live": None, "listed": {}, "rosters_mark": None}
    return one.model_copy(update=apart) == other.model_copy(update=apart)


_STATUSES = frozenset({LiveKind.OUT, LiveKind.DAY_TO_DAY, LiveKind.ACTIVE, LiveKind.RULED_OUT})


def _still_news(
    earlier: Sequence[LiveChange], newer: Sequence[LiveChange]
) -> tuple[LiveChange, ...]:
    """The day's earlier changes, without the ones a newer change to the same player replaces."""
    replaced = {(c.player_id, c.kind in _STATUSES) for c in newer}
    return tuple(c for c in earlier if (c.player_id, c.kind in _STATUSES) not in replaced)


def _with_words(fresh: LockBoard | None, old: LockBoard | None) -> LockBoard | None:
    """Claude's words on a lock call stay with that call. A changed call has none."""
    if fresh is None or old is None:
        return fresh
    words = {s.advice.recommendation_id: s.advice.claude for s in old.mine if s.advice is not None}
    return fresh.model_copy(
        update={
            "mine": tuple(
                s
                if s.advice is None
                else s.model_copy(
                    update={
                        "advice": s.advice.model_copy(
                            update={"claude": words.get(s.advice.recommendation_id)}
                        )
                    }
                )
                for s in fresh.mine
            )
        }
    )
