"""Is a league's data good enough to make calls from today (ADR 0057)?

Runs after the league is loaded and before anything is logged, in the daily run and again in the
weekly run that follows it, because either can log the same calls. A league that fails keeps its
recap and gets no moves, lock calls, forecast or Claude draft. Other leagues aren't affected.

What the runs already refuse to start without (a complete morning snapshot, `freshness`) isn't
checked again here.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.orm import Session

from fantasy_helper.domain.holds import Hold
from fantasy_helper.domain.league import League
from fantasy_helper.facts.weekly import TeamWeek, WeeklySheet
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.ingest import PLATFORM_NAMES, LeagueResult
from fantasy_helper.storage.repositories import nba

log = get_logger(__name__)

# A team with projections for fewer of its expected players than this holds the league's calls. A
# starting guess (2026-12-25): adjust it once real mornings show what's normal.
MIN_PROJECTED = 0.75
# And never for fewer missing players than this. Late in a week only a few of a team's players have
# a game left, so a couple of deep bench players nobody projects would fall under the share alone.
MIN_MISSING = 4
# How far past this week to look for games, to tell a gap in the schedule from the season's end.
LATER_GAMES = timedelta(days=30)


@dataclass(frozen=True)
class Preflight:
    held: tuple[Hold, ...] = ()
    gaps: int = 0  # expected players in the matchup with no projection for any game left


def preflight(
    session: Session, league: League, loaded: LeagueResult | None, week: WeeklySheet | None
) -> Preflight:
    """Never raises: a check that can't finish holds the calls. `loaded` is what this run's ingest
    said about the league; `week` is None when the week's facts couldn't be loaded, which leaves
    out the two checks that read them (the run reports that failure itself)."""
    try:
        with session.begin_nested():
            result = _check(session, league, loaded, week)
    except Exception as exc:
        log.error("preflight_broke", platform=league.platform.value, error=type(exc).__name__)
        return Preflight(held=(Hold.CHECK_FAILED,))
    if result.held:
        log.warning(
            "calls_held", platform=league.platform.value, reasons=[h.value for h in result.held]
        )
    return result


def _check(
    session: Session, league: League, loaded: LeagueResult | None, week: WeeklySheet | None
) -> Preflight:
    held: list[Hold] = []
    teams = _matchup_teams(week)
    if loaded is not None:
        ids = {t.team_external_id for t in teams} or {league.my_team_external_id or ""}
        if any(loaded.unresolved_by_team.get(team) for team in ids):
            held.append(Hold.PLAYERS_UNMATCHED)
        if loaded.unmapped_scoring:
            held.append(Hold.SCORING_UNKNOWN)
    if week is None:
        return Preflight(held=tuple(held))
    if _games_missing(session, league, week):
        # Without games nobody has a projection to miss, so the last check would say nothing.
        return Preflight(held=(*held, Hold.GAMES_MISSING))
    gaps = 0
    short = False
    for team in teams:
        expected, missing = projection_gaps(team)
        gaps += missing
        short = short or (missing >= MIN_MISSING and expected - missing < MIN_PROJECTED * expected)
    if short:
        held.append(Hold.PROJECTIONS_MISSING)
    return Preflight(held=tuple(held), gaps=gaps)


def _matchup_teams(week: WeeklySheet | None) -> list[TeamWeek]:
    if week is None:
        return []
    return [week.mine] if week.opponent is None else [week.mine, week.opponent]


def _games_missing(session: Session, league: League, week: WeeklySheet) -> bool:
    """No game at all this week, though the schedule has later ones. Without later ones the
    season is over, and there is nothing to call."""
    if nba.games_between(session, league.season, week.week_start, week.week_end):
        return False
    after = week.week_end + timedelta(days=1)
    return bool(nba.games_between(session, league.season, after, after + LATER_GAMES))


def projection_gaps(team: TeamWeek) -> tuple[int, int]:
    """(players whose team still plays this week, those of them no provider projects at all). A
    player ruled out has a projection: that he sits. Injured reserve isn't counted."""
    playing = [p for p in team.active if p.week.games or p.no_projection_days]
    return len(playing), sum(1 for p in playing if not p.week.games)


def held_problems(leagues: Sequence[tuple[League, Sequence[Hold]]]) -> list[str]:
    """What the phone hears: counts and kinds only, never names (ADR 0011)."""
    counts = Counter((PLATFORM_NAMES[lg.platform], tuple(held)) for lg, held in leagues if held)
    return [
        f"calls held for {n} {platform} league{'s' if n > 1 else ''}: "
        f"{'; '.join(h.why for h in held)}"
        for (platform, held), n in sorted(counts.items())
    ]
