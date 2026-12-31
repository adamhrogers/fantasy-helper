"""Grade the engine's saved calls (ADR 0041): load what's needed in batches, then hand each
headline call to `metrics.grade_call`. Reads only, saves nothing, makes no model call."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import MatchupCalendar
from fantasy_helper.domain.league import League, LeagueRules, Platform, ScoringType
from fantasy_helper.domain.recommendations import CallType
from fantasy_helper.engine.scoring import game_points
from fantasy_helper.evaluation import metrics
from fantasy_helper.evaluation.metrics import (
    Box,
    CallContext,
    CallGrade,
    Matchup,
    SavedCall,
    TypeSummary,
)
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.storage.repositories import league_data, nba, players
from fantasy_helper.storage.repositories import leagues as leagues_repo
from fantasy_helper.storage.repositories import recommendations as registry
from fantasy_helper.storage.tables import (
    MatchupRow,
    PlayerGameStatRow,
    RecommendationRow,
    stat_line,
)

log = get_logger(__name__)

INT4_MAX = 2**31 - 1  # a bigger saved number can't name a row in an integer column


@dataclass(frozen=True)
class GradeReport:
    summaries: tuple[TypeSummary, ...]  # one per graded call type, never combined
    grades: tuple[CallGrade, ...]  # every headline call
    leagues: dict[UUID, League]
    names: dict[UUID, str]  # player names, for the call list
    matchups: dict[UUID, Matchup | None]  # each odds call's matchup (call id), for the call list


def _saved(row: RecommendationRow) -> SavedCall:
    return SavedCall(
        id=row.id, league_id=row.league_id, call_type=row.call_type, key=row.dedupe_key,
        created_at=row.created_at, window_end=row.outcome_window_end,
        confidence=row.confidence, claim=row.claim, baseline_call=row.baseline_call,
        inputs=row.inputs, detail=row.detail,
    )  # fmt: skip


def _side_and_periods(
    row: MatchupRow, team: str
) -> tuple[bool, str | None, str, tuple[str, ...], tuple[str, ...]]:
    side = "home" if row.home_team == team else "away"
    other = "away" if side == "home" else "home"

    detail = row.detail if isinstance(row.detail, dict) else {}  # anything else lists no periods

    def periods(which: str) -> tuple[str, ...]:
        raw = detail.get(which)
        by = raw.get("points_by_period") if isinstance(raw, dict) else None
        return tuple(str(k) for k in by) if isinstance(by, dict) else ()

    return row.away_team is not None, row.winner, side, periods(side), periods(other)


Finals = dict[tuple[int, str], float]


def _matchup(row: MatchupRow | None, team: str | None, finals: Finals | None) -> Matchup | None:
    """`finals`: a Sleeper league's, from its standings (ADR 0069). None for ESPN, which names the
    winner itself."""
    if row is None or team is None:
        return None
    has_opponent, winner, side, mine, theirs = _side_and_periods(row, team)
    if finals is None:
        return Matchup(has_opponent, winner, side, mine, theirs)
    home = finals.get((row.period, row.home_team))
    away = None if row.away_team is None else finals.get((row.period, row.away_team))
    if home is None or away is None:
        winner = None
    else:
        winner = "tie" if home == away else "home" if home > away else "away"
    return Matchup(has_opponent, winner, side, (), (), from_standings=True)


def grade_calls(
    session: Session,
    owner_id: UUID,
    now: datetime,
    *,
    agent_setup: str = metrics.ENGINE_AGENT_SETUP,
) -> GradeReport:
    """Grade one producer's calls in the owner's leagues: the engine's by default, or one AI
    setup's (ADR 0046). Producers are never mixed. `now` is read once by the caller."""
    league_list = leagues_repo.list_for_user(session, owner_id)
    leagues = {lg.id: lg for lg in league_list}
    rows = registry.calls_for_grading(
        session,
        list(leagues),
        agent_setup=agent_setup,
        call_types=[t.value for t in metrics.GRADED_TYPES],
    )
    calls = [_saved(r) for r in rows]
    heads, repeats = metrics.headline_calls(calls, agent_setup)

    # ---- one batch for each kind of data
    rules: dict[tuple[UUID, int], LeagueRules | None] = {}
    for call in heads:
        version = metrics.settings_version_of(call)
        if version is not None and version <= INT4_MAX and (call.league_id, version) not in rules:
            try:
                found = league_data.rules_at_version(session, call.league_id, version)
            except ValidationError:
                found = None  # rules that can't be read count as missing
            rules[(call.league_id, version)] = found
    wanted: set[UUID] = set()
    for call in heads:
        wanted |= metrics.referenced_players(call)
        for moves in (metrics.claim_moves(call.claim), metrics.claim_moves(call.baseline_call)):
            wanted |= {pid for _, pid in moves}
    names = {pid: name for pid, (name, _) in players.names_and_teams(session, list(wanted)).items()}
    rows_by_season: dict[int, dict[UUID, list[PlayerGameStatRow]]] = {}
    for season in {leagues[c.league_id].season for c in heads}:
        by_player: dict[UUID, list[PlayerGameStatRow]] = defaultdict(list)
        if wanted:
            for row in nba.box_scores(session, season, sorted(wanted, key=str)):
                by_player[row.player_id].append(row)
        rows_by_season[season] = by_player
    calendars = {
        (lg.season, lg.platform): nba.matchup_calendar(session, lg.season, lg.platform)
        for lg in {leagues[c.league_id].id: leagues[c.league_id] for c in heads}.values()
    }
    matchups = _load_matchups(session, heads, leagues)
    finals = {
        lid: league_data.weekly_finals(session, lid)
        for lid in {c.league_id for c in heads}
        if leagues[lid].platform is Platform.SLEEPER
    }

    grades: list[CallGrade] = []
    shown: dict[UUID, Matchup | None] = {}
    for call in heads:
        league = leagues[call.league_id]
        ctx = _context(call, league, rules, set(names), rows_by_season, calendars, matchups, finals)
        if call.call_type == CallType.MATCHUP_ODDS.value:
            shown[call.id] = ctx.matchup
        grades.append(metrics.grade_call(call, ctx, now))
    by_type: dict[str, list[CallGrade]] = defaultdict(list)
    for grade in grades:
        by_type[grade.call.call_type].append(grade)
    repeat_count: dict[str, int] = defaultdict(int)
    for call in repeats:
        repeat_count[call.call_type] += 1
    summaries = tuple(
        metrics.summarize(t, by_type[t.value], repeat_count[t.value]) for t in metrics.GRADED_TYPES
    )
    log.info("graded", headline=len(grades), repeats=len(repeats))
    return GradeReport(summaries, tuple(grades), leagues, names, shown)


def _load_matchups(
    session: Session, heads: list[SavedCall], leagues: dict[UUID, League]
) -> dict[tuple[UUID, int], list[MatchupRow]]:
    """Every matchup with the owner's team, for each odds call's saved week: one query a league.
    More than one for a week is kept as more than one, so no row order picks a matchup."""
    weeks: dict[UUID, set[int]] = defaultdict(set)
    for call in heads:
        week = metrics.saved_week(call)
        if call.call_type == CallType.MATCHUP_ODDS.value and week is not None and week <= INT4_MAX:
            weeks[call.league_id].add(week)
    found: dict[tuple[UUID, int], list[MatchupRow]] = defaultdict(list)
    for league_id, periods in weeks.items():
        team = leagues[league_id].my_team_external_id
        if team is None:
            continue
        for row in league_data.matchups_in_periods(session, league_id, sorted(periods)):
            if team in (row.home_team, row.away_team):
                found[(league_id, row.period)].append(row)
    return found


def _context(
    call: SavedCall,
    league: League,
    rules: dict[tuple[UUID, int], LeagueRules | None],
    existing: set[UUID],
    rows_by_season: dict[int, dict[UUID, list[PlayerGameStatRow]]],
    calendars: dict[tuple[int, Platform], MatchupCalendar | None],
    matchups: dict[tuple[UUID, int], list[MatchupRow]],
    finals: dict[UUID, Finals],
) -> CallContext:
    version = metrics.settings_version_of(call)
    league_rules = rules.get((call.league_id, version)) if version is not None else None
    wanted = metrics.referenced_players(call)
    boxes: dict[UUID, list[Box]] = {}
    points_league = league_rules is not None and league_rules.scoring.scoring_type is (
        ScoringType.POINTS
    )
    if league_rules is not None and points_league:
        for pid in wanted:
            boxes[pid] = [
                Box(
                    row.game_id, row.game_date, row.played,
                    game_points(stat_line(row), league_rules.scoring) if row.played else 0.0,
                )
                for row in sorted(
                    rows_by_season[league.season].get(pid, []), key=lambda r: str(r.game_id)
                )
            ]  # fmt: skip
    week = metrics.saved_week(call)
    candidates = (
        matchups.get((call.league_id, week), []) if week is not None else []
    )  # none past INT4_MAX
    found = candidates[0] if len(candidates) == 1 else None  # two or more: no matchup found
    return CallContext(
        rules_found=league_rules is not None,
        points_league=points_league,
        existing_players=frozenset(wanted & existing),
        boxes=boxes,
        is_espn=league.platform is Platform.ESPN,
        matchup=_matchup(found, league.my_team_external_id, finals.get(league.id)),
        calendar=calendars.get((league.season, league.platform)),
    )
