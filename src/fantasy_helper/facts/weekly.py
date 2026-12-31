"""Facts for the weekly overview: one sheet per league, for the rest of the matchup week.

The week is dated: the matchup week's days (Monday to Sunday, week 1 from opening night; ESPN's
All-Star matchup is two weeks), and
only games that haven't tipped yet. The weekly run happens before the day's games, so on a
Monday morning that's the whole week; run mid-week, it's what's left.

Mid-week, points already banked come from our box scores (one truth, ADR 0022) times who was in
a starting slot each finished day (ESPN's lineup for that day, stored by ingest). ESPN's own
daily totals are read only to check that figure. Lock-in leagues have no banked figure: each
starter counts one game, so the projection covers his whole week (a locked game, the games he has
played, the games to come). Locks come from the user's taps, the opponent's included (ADR 0037).

Per game, the projection is the provider's projection for that game when there is one (Sleeper's
per-game rows, RotoWire's numbers), then a per-game season average (Sleeper, then ESPN); each is
scored by this league's rules and given a spread from the player's own box scores.
"""

import hashlib
from collections import defaultdict
from collections.abc import Sequence, Set
from dataclasses import dataclass, field
from datetime import date, datetime, time
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.adapters.espn.mapper import scoring_period_of
from fantasy_helper.domain.calendar import NBA_TIMEZONE, sleeper_week_of
from fantasy_helper.domain.league import (
    AcquisitionLimits,
    League,
    LeagueRules,
    LineupMode,
    Platform,
)
from fantasy_helper.domain.locks import first_locked_game
from fantasy_helper.domain.player import Position
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.engine.distributions import (
    GameDistribution,
    game_distribution,
    league_cv,
)
from fantasy_helper.engine.schedule import PlayerWeek
from fantasy_helper.engine.scoring import game_points
from fantasy_helper.facts.availability import NO_NEWS, SITTING, GameNews, chances_to_play, listings
from fantasy_helper.facts.lock_in import MissingFactsError
from fantasy_helper.facts.projections import ProjectionBook, snapshots_as_of
from fantasy_helper.facts.widening import measured_widening
from fantasy_helper.storage.repositories import game_locks, league_data, nba, players
from fantasy_helper.storage.tables import PlayerGameStatRow, stat_line

FREE_AGENT = "FA"
IR = "IR"
BENCHED = frozenset({"BENCH", "IR"})


@dataclass(frozen=True)
class WeekPlayer:
    player_id: UUID
    name: str
    nba_team: str | None
    positions: tuple[Position, ...]
    slot: str  # roster slot, or "FA" for a free agent
    week: PlayerWeek  # his games left this week, with distributions
    season_per_game: float | None = None  # his average this season (3+ games), league scoring
    # Lock-in leagues: his latest game's score while it can still be locked (his next game
    # hasn't tipped). None otherwise.
    lockable_points: float | None = None
    # Lock-in leagues: the score of the game the user says they locked this week (ADR 0034). His
    # week is settled: it counts at this score, whatever he does after.
    locked_points: float | None = None
    # Lock-in leagues: his scores in the games he has played this week before today, in order.
    # With no game left and nothing to lock, the game that counts is one of these (ADR 0037).
    played_points: tuple[float, ...] = ()
    # The days of those games: same order and length as `played_points`. Empty when not known.
    played_days: tuple[date, ...] = ()
    # The day of the locked game (None: no lock, or not known).
    locked_day: date | None = None
    # Days his team plays that no provider projects him for: those games can't count, and the
    # report says so. None: not known (a hand-built player).
    no_projection_days: tuple[date, ...] = ()
    team_games_this_week: int | None = None  # all his team's games this matchup week

    @property
    def expected(self) -> float:
        return sum(d.expected for _, d in self.week.games)

    @property
    def per_game(self) -> float:
        return self.expected / len(self.week.games) if self.week.games else 0.0


@dataclass(frozen=True)
class TeamWeek:
    team_external_id: str
    name: str
    players: tuple[WeekPlayer, ...]

    @property
    def active(self) -> list[WeekPlayer]:
        """Everyone who can be started: not on IR."""
        return [p for p in self.players if p.slot != IR]


@dataclass(frozen=True)
class WeeklySheet:
    league: League
    rules: LeagueRules
    settings_version: int
    week: int
    week_start: date
    week_end: date
    # The Monday-to-Sunday week, numbered from opening night. It is `week`, except from the second
    # half of ESPN's All-Star matchup on. A streaming call's key uses it, so a move suggested again
    # in that second week is a new call with its own numbers.
    calendar_week: int
    from_day: date  # the first day counted (today, or the week's first day)
    as_of: datetime
    mine: TeamWeek
    opponent: TeamWeek | None
    free_agents: tuple[WeekPlayer, ...]
    adds_left: int | None  # None: no limit
    adds_allowed: int | None  # this week's limit; None: no limit
    projection_snapshot_ids: tuple[UUID, ...]
    first_tip_utc: datetime | None  # the earliest game left this week, for call deadlines
    # Points banked this week before today, from our box scores and each day's lineup. None when
    # unknown (a lock-in league, or a finished game day without a stored lineup).
    my_banked: float | None = None
    their_banked: float | None = None
    # The same points day by day (they sum to the totals above): the solid line of the chart. A
    # day with no game isn't listed. None exactly when the total above is.
    my_banked_by_day: dict[date, float] | None = None
    their_banked_by_day: dict[date, float] | None = None
    # ESPN's own daily totals for the same days, summed: a check only. None unless ESPN reported
    # every finished game day (a missing day is unknown, not zero), or the league isn't ESPN.
    my_banked_reported: float | None = None
    their_banked_reported: float | None = None
    # ESPN's matchup has points from before `week_start`, so it began earlier than our calendar
    # says (the All-Star break is already allowed for): the matchup forecast is skipped rather
    # than guessed.
    period_mismatch: bool = False
    # Every other rostered team (not mine, not the opponent), loaded only when asked for: the
    # weekly run values every rostered player for the tool server's cards (ADR 0051).
    others: tuple[TeamWeek, ...] = ()
    # Every matchup's two teams this week, and each team's points banked before today (None as
    # above), loaded with `others`: the daily run saves a forecast of each (ADR 0070).
    pairings: tuple[tuple[str, str], ...] = ()
    banked_by_team: dict[str, float | None] = field(default_factory=dict)
    # What the matchup's spread is multiplied by: how far finals in this league really land from
    # the projection. 1 for a week saved before there was one.
    widening: float = 1.0
    # Everyone listed out, suspended or day to day now, on any team or none: also a free agent
    # with no game left this week, who isn't in `free_agents`.
    listed: dict[UUID, InjuryStatus] = field(default_factory=dict)
    rosters_mark: str | None = None  # `rosters_mark` of every team's, as loaded


def rosters_mark(rosters: Sequence[tuple[str, UUID, str]]) -> str:
    """The same for the same rosters, whatever their order: to see later whether they're still the
    ones some numbers were worked out from (ADR 0074)."""
    text = "\n".join(sorted(f"{team} {pid} {slot}" for team, pid, slot in rosters))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def load_weekly(
    session: Session,
    league: League,
    *,
    now: datetime,
    box_scores: Sequence[PlayerGameStatRow] | None = None,
    all_teams: bool = False,
    news: GameNews = NO_NEWS,
    joined_late: Set[UUID] = frozenset(),
) -> WeeklySheet:
    """`box_scores` lets a run load the season's box scores once for every league. `all_teams`
    also builds every other rostered team (`others`) and what each matchup has banked; their players
    are already loaded, so it adds one small query, and their games' distributions. `joined_late`
    are the players added today after their game had started."""
    rules_row = league_data.latest_rules(session, league.id)
    calendar = nba.matchup_calendar(session, league.season, league.platform)
    if rules_row is None or calendar is None or league.my_team_external_id is None:
        raise MissingFactsError("settings, schedule or my team aren't loaded yet")
    version, rules = rules_row
    today = now.astimezone(NBA_TIMEZONE).date()
    opening = calendar.opening
    week = calendar.week_of(today)
    week_start, week_end = calendar.bounds(week)
    from_day = max(week_start, today)

    # Games still counting: today's (even if they've tipped: their box scores aren't in yet, so
    # they're projected) and every later one this week. Banked points cover the days before.
    games_by_team: dict[str, list[tuple[datetime, date]]] = defaultdict(list)
    team_week: dict[str, list[tuple[datetime, date]]] = defaultdict(list)
    future_tips: list[datetime] = []
    day_of_game: dict[UUID, date] = {}
    for game_id, tip, day, home, away in nba.games_between(
        session, league.season, week_start, week_end
    ):
        day_of_game[game_id] = day
        for team_code in (home, away):
            team_week[team_code].append((tip, day))
            if day >= from_day:
                games_by_team[team_code].append((tip, day))
        if day >= from_day and tip > now:
            future_tips.append(tip)
    lock_in = rules.lineup_mode is LineupMode.LOCK_IN

    rosters = league_data.latest_rosters(session, league.id)
    rostered = {pid for _, pid, _ in rosters}
    # Sleeper's per-game projections go by the calendar week, whatever the league's platform.
    calendar_week = sleeper_week_of(opening, today)
    snapshots = snapshots_as_of(session, calendar_week, now)
    pool = players.with_external_id(session, league.platform.value)
    candidates = nba.projected_players(session, [s for s in snapshots.values() if s])
    fa_ids = [pid for pid in candidates if pid in pool and pid not in rostered]
    ids = list(rostered) + fa_ids
    profiles = players.profiles(session, ids)
    listed = listings(session, ids, news=news)
    book = ProjectionBook(
        session, snapshots, ids, {pid for pid, status in listed.items() if status in SITTING}
    )
    chances = chances_to_play(
        session, league.season, listed, before=today, box_scores=box_scores, news=news
    )
    history, prior_cv, by_day, by_game = _scored_history(session, league, rules, box_scores)
    locked_points = _locked_points(
        session, league, lock_in, week_start, today, day_of_game, by_game
    )
    played_this_week: dict[UUID, list[float]] = defaultdict(list)
    played_days_this_week: dict[UUID, list[date]] = defaultdict(list)
    if lock_in:
        this_week = [kv for kv in by_day.items() if week_start <= kv[0][1] < today]
        for (pid, day), pts in sorted(this_week, key=lambda kv: kv[0][1]):
            played_this_week[pid].append(pts)
            played_days_this_week[pid].append(day)

    def week_player(pid: UUID, slot: str) -> WeekPlayer | None:
        if pid not in profiles:
            return None
        name, team, positions = profiles[pid]
        games = []
        no_projection: list[date] = []
        for tip, day in sorted(games_by_team.get(team or "", [])):
            if (slot == FREE_AGENT or pid in joined_late) and tip <= now:
                continue  # added too late for a game that's started
            settled = news.chance(pid, day)
            plays = chances.get(pid, 1.0) if settled is None else settled
            projection = book.for_game(pid, day)
            if projection is None:
                no_projection.append(day)
                continue
            if not rules.scoring.weights:  # categories: a game counts as a game
                dist = GameDistribution(1.0, 0.0, plays if projection else 0.0)
            else:
                dist = game_distribution(
                    projection, rules.scoring, history=history.get(pid, []),
                    stat_sds={}, prior_cv=prior_cv, play_probability=plays,
                )  # fmt: skip
            games.append((day, dist))
        pos = tuple(Position(p) for p in positions)
        played = history.get(pid, [])
        season = sum(played) / len(played) if len(played) >= 3 else None
        lockable = (
            _lockable(pid, team_week.get(team or "", []), by_day, week_start, today, now)
            if lock_in
            else None
        )
        return WeekPlayer(
            pid, name, team, pos, slot, PlayerWeek(pid, pos, tuple(games)), season, lockable,
            locked_points=locked_points[pid][0] if pid in locked_points else None,
            locked_day=locked_points[pid][1] if pid in locked_points else None,
            played_points=tuple(played_this_week.get(pid, ())),
            played_days=tuple(played_days_this_week.get(pid, ())),
            no_projection_days=tuple(no_projection),
            team_games_this_week=len(team_week.get(team or "", [])),
        )  # fmt: skip

    names = league_data.team_names(session, league.id)

    def team(team_id: str) -> TeamWeek:
        members = [week_player(pid, slot) for t, pid, slot in rosters if t == team_id]
        name = names.get(team_id, "").strip() or team_id
        return TeamWeek(team_id, name, tuple(p for p in members if p))

    opp_id = league_data.opponent(session, league.id, week, league.my_team_external_id)
    free_agents = tuple(
        p
        for p in (week_player(pid, FREE_AGENT) for pid in fa_ids)
        if p is not None and p.week.games
    )
    my_daily = their_daily = None
    reported = their_reported = None
    mismatch = False
    if league.platform is Platform.ESPN:
        reported_by_day = league_data.reported_team_points(
            session, league.id, week, league.my_team_external_id
        )
        mismatch = period_started_before(reported_by_day, scoring_period_of(week_start, opening))
        if mismatch:
            opp_id = None
    pairs = (
        tuple(league_data.pairings(session, league.id, week))
        if all_teams and rules.scoring.weights and not mismatch
        else ()
    )
    banked_by_team: dict[str, float | None] = {}
    if not mismatch and rules.lineup_mode is LineupMode.DAILY and rules.scoring.weights:
        days = _game_days(session, league.season, week_start, today)
        lineups = {day: league_data.roster_on(session, league.id, day) for day in days}
        my_daily = _banked_by_day(league.my_team_external_id, lineups, by_day)
        if opp_id:
            their_daily = _banked_by_day(opp_id, lineups, by_day)
        banked_by_team = {
            t: _total(_banked_by_day(t, lineups, by_day)) for pair in pairs for t in pair
        }
        if league.platform is Platform.ESPN:
            reported = _reported_through(reported_by_day, days, opening)
            if opp_id:
                their_by_day = league_data.reported_team_points(session, league.id, week, opp_id)
                their_reported = _reported_through(their_by_day, days, opening)
    adds_left, adds_allowed = _add_budget(session, league, rules, week_start, week_end)
    return WeeklySheet(
        league=league, rules=rules, settings_version=version, week=week,
        week_start=week_start, week_end=week_end, calendar_week=calendar_week, from_day=from_day,
        as_of=now,
        mine=team(league.my_team_external_id),
        opponent=team(opp_id) if opp_id else None,
        free_agents=free_agents,
        adds_left=adds_left,
        adds_allowed=adds_allowed,
        projection_snapshot_ids=tuple(s for s in snapshots.values() if s),
        first_tip_utc=min(future_tips) if future_tips else None,
        my_banked=_total(my_daily), their_banked=_total(their_daily),
        my_banked_by_day=my_daily, their_banked_by_day=their_daily,
        my_banked_reported=reported, their_banked_reported=their_reported,
        period_mismatch=mismatch,
        others=tuple(
            team(t) for t in sorted({t for t, _, _ in rosters})
            if t not in (league.my_team_external_id, opp_id)
        ) if all_teams else (),
        pairings=pairs, banked_by_team=banked_by_team,
        widening=(
            measured_widening(session, league, week, today, lock_in=lock_in)
            if rules.scoring.weights
            else 1.0
        ),
        listed=listed, rosters_mark=rosters_mark(rosters),
    )  # fmt: skip


def _locked_points(
    session: Session,
    league: League,
    lock_in: bool,
    week_start: date,
    today: date,
    day_of_game: dict[UUID, date],
    by_game: dict[tuple[UUID, UUID], float],
) -> dict[UUID, tuple[float, date | None]]:
    """Each player's locked game's score and day this week, from what the user told the app
    (ADR 0034), counted from our box scores in this league's scoring: the first game tapped
    among his games this week that finished before today, that he played, with the box score in.
    The daily report applies the same rule (`first_locked_game`)."""
    if not lock_in:
        return {}
    taps: dict[UUID, list[UUID]] = defaultdict(list)
    since = datetime.combine(week_start, time(0), NBA_TIMEZONE)
    for lock in game_locks.for_league_since(session, league.id, since):
        taps[lock.player_id].append(lock.game_id)
    out: dict[UUID, tuple[float, date | None]] = {}
    for pid, tapped in taps.items():
        qualifying = {
            game_id
            for game_id in tapped
            if (pid, game_id) in by_game and day_of_game.get(game_id, today) < today
        }
        chosen = first_locked_game(tapped, qualifying)
        if chosen is not None:
            out[pid] = (by_game[(pid, chosen)], day_of_game.get(chosen))
    return out


def _scored_history(
    session: Session,
    league: League,
    rules: LeagueRules,
    rows: Sequence[PlayerGameStatRow] | None = None,
) -> tuple[
    dict[UUID, list[float]], float, dict[tuple[UUID, date], float], dict[tuple[UUID, UUID], float]
]:
    """Each player's played games this season in this league's scoring, the league's spread
    prior, and each player's points by game day and by game."""
    history: dict[UUID, list[float]] = defaultdict(list)
    by_day: dict[tuple[UUID, date], float] = {}
    by_game: dict[tuple[UUID, UUID], float] = {}
    if rules.scoring.weights:
        for row in rows if rows is not None else nba.box_scores(session, league.season):
            if row.played:
                points = game_points(stat_line(row), rules.scoring)
                history[row.player_id].append(points)
                by_day[(row.player_id, row.game_date)] = points
                by_game[(row.player_id, row.game_id)] = points
    return history, league_cv(list(history.values())), by_day, by_game


def _game_days(session: Session, season: int, week_start: date, today: date) -> list[date]:
    """Days of this week before today with at least one NBA game (election day had none)."""
    if today <= week_start:
        return []
    last = date.fromordinal(today.toordinal() - 1)
    return sorted({day for _, _, day, _, _ in nba.games_between(session, season, week_start, last)})


def _banked_by_day(
    team_id: str,
    lineups: dict[date, list[tuple[str, UUID, str]]],
    by_day: dict[tuple[UUID, date], float],
) -> dict[date, float] | None:
    """A team's points on each finished day: that day's starters times their box score points."""
    banked: dict[date, float] = {}
    for day, everyone in lineups.items():
        lineup = [(pid, slot) for team, pid, slot in everyone if team == team_id]
        if not lineup:
            return None  # no lineup stored for a game day: unknown, not zero
        banked[day] = sum(
            by_day.get((pid, day), 0.0) for pid, slot in lineup if slot not in BENCHED
        )
    return banked


def _total(banked: dict[date, float] | None) -> float | None:
    return None if banked is None else round(sum(banked.values()), 2)


def _reported_through(
    reported_by_period: dict[int, float], days: Sequence[date], opening: date
) -> float | None:
    """What the platform reports for the same days, summed, only when it reports EVERY one of
    them (ESPN sends an explicit zero for a day with nothing, so a missing day is unknown, not
    zero). None otherwise, or with no days: no check."""
    periods = [scoring_period_of(d, opening) for d in days]
    if not periods or any(p not in reported_by_period for p in periods):
        return None
    return sum(reported_by_period[p] for p in periods)


def matchup_add_limit(limits: AcquisitionLimits, game_days: int) -> int | None:
    """Adds allowed in a matchup with `game_days` days that have an NBA game. ESPN's per-day rate
    skips days without one: in the weeks of election day and Thanksgiving, no team in the points
    league made more than 3 adds, against 4 in full weeks (checked 2026-12-25). None: no limit."""
    if limits.per_matchup_per_day is not None:
        return round(limits.per_matchup_per_day * game_days)
    return limits.per_matchup


def period_started_before(reported_by_period: dict[int, float], first_period: int) -> bool:
    """ESPN's matchup has points from before the first day we think it has."""
    return any(period < first_period for period in reported_by_period)


def _lockable(
    player_id: UUID,
    team_games: Sequence[tuple[datetime, date]],
    by_day: dict[tuple[UUID, date], float],
    week_start: date,
    today: date,
    now: datetime,
) -> float | None:
    """His latest game this week before today, if it can still be locked: his team's next game
    hasn't tipped. (A game he sat out tipped in between closes the window too.)"""
    played = sorted(day for (pid, day) in by_day if pid == player_id and week_start <= day < today)
    if not played:
        return None
    latest = played[-1]
    later = sorted(tip for tip, day in team_games if day > latest)
    if later and later[0] <= now:
        return None
    return by_day[(player_id, latest)]


def _add_budget(
    session: Session, league: League, rules: LeagueRules, week_start: date, week_end: date
) -> tuple[int | None, int | None]:
    """(adds left, adds allowed) this matchup; (None, None) when the league has no limit."""
    games = nba.games_between(session, league.season, week_start, week_end)
    game_days = {day for _, _, day, _, _ in games}
    allowed = matchup_add_limit(rules.acquisition_limits, len(game_days))
    if allowed is None:
        return None, None
    since = datetime.combine(week_start, time(0), NBA_TIMEZONE)
    used = league_data.adds_since(session, league.id, league.my_team_external_id or "", since)
    return max(allowed - used, 0), allowed


def expected_week(players: Sequence[WeekPlayer]) -> list[PlayerWeek]:
    return [p.week for p in players]


def is_points_league(sheet: WeeklySheet) -> bool:
    return bool(sheet.rules.scoring.weights)


def distribution_for_count(week: PlayerWeek) -> PlayerWeek:
    """Categories leagues: every game counts as 1, so lineups maximize games started."""
    games = tuple((d, GameDistribution(1.0, 0.0, g.play_probability)) for d, g in week.games)
    return PlayerWeek(week.player_id, week.positions, games)
