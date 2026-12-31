"""Facts for lock-or-pass calls in a lock-in league: one sheet per league per morning.

Everything here is loaded from the database and handed to the engine as plain values:
- the league's rules (its own scoring, ADR 0022)
- my starters, each with his most recent game this week (the one he can still lock, until his
  next game tips off), his earlier games, and his games still to come with their distributions
- what Sleeper's weekly number shows, kept as a diagnostic only. Tested against Adam's actual
  locks on 2026-11-06 it fits no rule (it flips between pulls minutes apart, for locked, open
  and bench players alike), so it's never shown and never a filter
  (docs/spikes/m2-scoring-check.md). Locks have to come from the user, who taps "I locked" on a
  card (ADR 0034): those are the locks read here, and a player already locked this week has
  nothing left to decide.
- the opponent's starters, each with the games he has played this week and the one the user says
  he locked (ADR 0037). Untapped means not known, never "not locked".
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import (
    NBA_TIMEZONE,
    sleeper_week_bounds,
    sleeper_week_of,
)
from fantasy_helper.domain.league import NON_STARTING_SLOTS, League, LeagueRules
from fantasy_helper.domain.locks import first_locked_game
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.stats import Stat
from fantasy_helper.engine.distributions import (
    GameDistribution,
    game_distribution,
    league_cv,
    shrunk_sd,
)
from fantasy_helper.engine.scoring import game_points
from fantasy_helper.facts.availability import (
    SITTING,
    chances_to_play,
    listings,
    season_fallback,
)
from fantasy_helper.storage.repositories import game_locks, league_data, nba, players
from fantasy_helper.storage.tables import PlayerGameStatRow, stat_line

MATCH_TOLERANCE = 0.01
BONUS_STAT_PRIOR_CV = 0.35


class SleeperShows(StrEnum):
    """Diagnostic only: which of his games Sleeper's weekly number matches. It doesn't show
    locks (tested against real locks, 2026-11-06), so it's never shown and never a filter."""

    LATEST = "latest"  # his most recent game's score
    EARLIER = "earlier"  # an earlier game's score
    NO_MATCH = "no_match"  # no game matches (no matchup data, or the stat feeds differ)


class ProjectionSource(StrEnum):
    GAME = "game"  # the provider's projection for that game
    SEASON = "season"  # the provider's per-game season average
    OWN_AVERAGE = "own_average"  # no projection: his own average this season


@dataclass(frozen=True)
class GameScore:
    game_id: UUID
    game_date: date
    points: float
    played: bool


@dataclass(frozen=True)
class UpcomingGame:
    game_id: UUID
    tip_utc: datetime
    game_date: date
    distribution: GameDistribution
    source: ProjectionSource


@dataclass(frozen=True)
class StarterWeek:
    player_id: UUID
    name: str
    team: str | None
    slot: str
    latest: GameScore | None  # his most recent game this week: lockable until his next tip
    earlier: tuple[GameScore, ...]
    upcoming: tuple[UpcomingGame, ...]
    reported_points: float | None
    sleeper_shows: SleeperShows
    # His next game has tipped (or finished, box score not in yet): the latest game can't be
    # locked any more, and the next decision comes after that game.
    window_closed: bool = False
    # The game the user says they locked this week (ADR 0034). Once set there is nothing left to
    # decide for him until next week: only a locked game counts.
    locked: GameScore | None = None


@dataclass(frozen=True)
class OpponentStarter:
    player_id: UUID
    name: str
    slot: str
    games: tuple[GameScore, ...]  # the games he has played this week before today, in order
    # The game the user says the opponent locked (ADR 0037). None: not told, so not known.
    locked: GameScore | None = None


@dataclass(frozen=True)
class OpponentWeek:
    team: str  # the platform's team ID
    name: str
    starters: tuple[OpponentStarter, ...]  # his stored lineup, starting slots only

    @property
    def untold(self) -> int:
        """Starters with a game played this week and no lock tapped: the part that's unknown."""
        return sum(1 for s in self.starters if s.games and s.locked is None)


@dataclass(frozen=True)
class LockInSheet:
    league: League
    rules: LeagueRules
    settings_version: int
    for_date: date  # the morning the calls are for (Eastern time)
    week: int
    week_start: date
    week_end: date
    projection_snapshot_ids: tuple[UUID, ...]
    prior_cv: float
    starters: tuple[StarterWeek, ...]
    opponent: OpponentWeek | None = None  # None: no matchup stored for this week


class MissingFactsError(Exception):
    """Something the sheet needs isn't loaded yet (run `fh ingest`)."""


def load_lock_in(
    session: Session,
    league: League,
    *,
    now: datetime,
    box_scores: Sequence[PlayerGameStatRow] | None = None,
) -> LockInSheet:
    """`box_scores` lets a run load the season's box scores once for every league."""
    rules_row = league_data.latest_rules(session, league.id)
    if rules_row is None:
        raise MissingFactsError("no settings for this league yet")
    version, rules = rules_row
    opening = nba.season_start(session, league.season)
    if opening is None:
        raise MissingFactsError("no schedule for this season yet")
    if league.my_team_external_id is None:
        raise MissingFactsError("the league has no team marked as mine")
    today = now.astimezone(NBA_TIMEZONE).date()
    week = sleeper_week_of(opening, today)
    week_start, week_end = sleeper_week_bounds(opening, week)

    lineup = [
        (pid, slot)
        for pid, slot in league_data.latest_roster(session, league.id, league.my_team_external_id)
        if slot not in NON_STARTING_SLOTS
    ]
    ids = [pid for pid, _ in lineup]
    names = players.names_and_teams(session, ids)
    listed = listings(session, ids)
    # A day to day player's games still count in full here (ADR 0063).
    out = {pid: status for pid, status in listed.items() if status in SITTING}
    sleeper_ids = players.external_ids(session, ids, "sleeper")
    reported = league_data.reported_player_points(
        session, league.id, week, league.my_team_external_id
    )

    # Everyone's played games, scored by this league: the prior spread comes from all of them.
    all_rows = box_scores if box_scores is not None else nba.box_scores(session, league.season)
    chances = chances_to_play(session, league.season, out, before=today, box_scores=all_rows)
    scored: dict[UUID, list[tuple[PlayerGameStatRow, float]]] = defaultdict(list)
    for row in all_rows:
        scored[row.player_id].append((row, game_points(stat_line(row), rules.scoring)))
    prior_cv = league_cv([[pts for row, pts in games if row.played] for games in scored.values()])

    game_snapshot = nba.latest_projection_snapshot(
        session, Provider.SLEEPER, ProjectionScope.WEEK, str(week), now
    )
    season_snapshot = nba.latest_projection_snapshot(
        session, Provider.SLEEPER, ProjectionScope.SEASON, None, now
    )
    per_game = _projections(session, game_snapshot, ids, by_date=True)
    season_avg = _projections(session, season_snapshot, ids, by_date=False)

    # What the user told the app this week, by player: his locked game, the first one tapped.
    # A lock matches by game, so one from an earlier week never counts for this one.
    taps: dict[UUID, list[UUID]] = defaultdict(list)
    week_opens = datetime.combine(week_start, time(0), NBA_TIMEZONE)
    for lock in game_locks.for_league_since(session, league.id, week_opens):
        taps[lock.player_id].append(lock.game_id)

    starters = []
    for pid, slot in lineup:
        name, team = names.get(pid, ("Unknown player", None))
        games = scored.get(pid, [])
        week_games = [
            GameScore(row.game_id, row.game_date, pts, row.played)
            for row, pts in games
            if week_start <= row.game_date < today
        ]
        latest = week_games[-1] if week_games else None  # box scores come in date order
        # Only finished games he played can be locked (the same rule the weekly overview uses).
        by_game = {g.game_id: g for g in week_games if g.played}
        locked_id = first_locked_game(taps.get(pid, ()), by_game)
        locked = by_game[locked_id] if locked_id is not None else None
        earlier = tuple(week_games[:-1])
        history = [pts for row, pts in games if row.played]
        after = latest.game_date if latest else week_start - timedelta(days=1)
        upcoming, window_closed = _upcoming(
            session, league, team, after, week_end, now,
            projections_by_date=per_game.get(pid, {}),
            season_projection=season_fallback(season_avg.get(pid, {}).get(None), pid, set(out)),
            rules=rules, history=history, prior_cv=prior_cv, plays=chances.get(pid, 1.0),
            stat_history={  # the stats the league's bonuses are on, game by game
                stat: [stat_line(row).get(stat, 0.0) for row, _ in games if row.played]
                for stat in {b.stat for b in rules.scoring.bonuses}
            },
        )  # fmt: skip
        sleeper_id = sleeper_ids.get(pid)
        points = reported.get(sleeper_id) if reported is not None and sleeper_id else None
        starters.append(
            StarterWeek(
                player_id=pid,
                name=name,
                team=team,
                slot=slot,
                latest=latest,
                earlier=earlier,
                upcoming=upcoming,
                reported_points=points,
                sleeper_shows=sleeper_shows(points, latest, earlier),
                window_closed=window_closed,
                locked=locked,
            )
        )
    return LockInSheet(
        league=league, rules=rules, settings_version=version, for_date=today, week=week,
        week_start=week_start, week_end=week_end,
        projection_snapshot_ids=tuple(s for s in (game_snapshot, season_snapshot) if s),
        prior_cv=prior_cv, starters=tuple(starters),
        opponent=_opponent_week(
            session, league.id, league.my_team_external_id, week, week_start, today, scored, taps
        ),
    )  # fmt: skip


def _opponent_week(
    session: Session,
    league_id: UUID,
    me: str,
    week: int,
    week_start: date,
    today: date,
    scored: dict[UUID, list[tuple[PlayerGameStatRow, float]]],
    taps: dict[UUID, list[UUID]],
) -> OpponentWeek | None:
    """The opponent's stored lineup, each starter with his played games this week (scored by our
    box scores, ADR 0022) and the one the user tapped as locked, if any."""
    team = league_data.opponent(session, league_id, week, me)
    if team is None:
        return None
    lineup = [
        (pid, slot)
        for pid, slot in league_data.latest_roster(session, league_id, team)
        if slot not in NON_STARTING_SLOTS
    ]
    names = players.names_and_teams(session, [pid for pid, _ in lineup])
    starters = []
    for pid, slot in lineup:
        games = tuple(
            GameScore(row.game_id, row.game_date, pts, row.played)
            for row, pts in scored.get(pid, [])
            if row.played and week_start <= row.game_date < today
        )
        # The same rule as my own locks: the first tap among the games he played (ADR 0034).
        by_game = {g.game_id: g for g in games}
        locked_id = first_locked_game(taps.get(pid, ()), by_game)
        locked = by_game[locked_id] if locked_id is not None else None
        name = names.get(pid, ("Unknown player", None))[0]
        starters.append(OpponentStarter(pid, name, slot, games, locked))
    return OpponentWeek(
        team=team,
        name=league_data.team_names(session, league_id).get(team, "Your opponent"),
        starters=tuple(starters),
    )


def sleeper_shows(
    reported: float | None, latest: GameScore | None, earlier: tuple[GameScore, ...]
) -> SleeperShows:
    """Classify Sleeper's weekly number against his games, for diagnostics and later analysis.
    It is not a lock signal (see SleeperShows)."""
    if reported is None or latest is None:
        return SleeperShows.NO_MATCH
    matches_last = abs(reported - latest.points) < MATCH_TOLERANCE
    matches_earlier = any(abs(reported - g.points) < MATCH_TOLERANCE for g in earlier)
    if matches_earlier and not matches_last:
        return SleeperShows.EARLIER
    if matches_last or not earlier:
        return SleeperShows.LATEST
    return SleeperShows.NO_MATCH


def _projections(
    session: Session, snapshot_id: UUID | None, ids: list[UUID], *, by_date: bool
) -> dict[UUID, dict[date | None, dict[Stat, float]]]:
    if snapshot_id is None:
        return {}
    out: dict[UUID, dict[date | None, dict[Stat, float]]] = defaultdict(dict)
    for row in nba.projection_rows(session, snapshot_id, ids):
        key = row.game_date if by_date else None
        # A per-game row the provider left empty (0 games) means "not expected to play".
        out[row.player_id][key] = {} if row.games == 0 else stat_line(row)
    return out


def _upcoming(
    session: Session,
    league: League,
    team: str | None,
    after: date,
    week_end: date,
    now: datetime,
    *,
    projections_by_date: dict[date | None, dict[Stat, float]],
    season_projection: dict[Stat, float] | None,
    rules: LeagueRules,
    history: list[float],
    prior_cv: float,
    stat_history: dict[Stat, list[float]],
    plays: float,
) -> tuple[tuple[UpcomingGame, ...], bool]:
    """His team's games after `after` this week, and whether the next one has already tipped
    (which closes the window to lock his latest game)."""
    if team is None:
        return (), False
    games = nba.team_games(session, league.season, team, after + timedelta(days=1), week_end)
    if games and games[0][1] <= now:
        return (), True
    out = []
    for game_id, tip, day in games:
        if day in projections_by_date:
            projection, source = projections_by_date[day], ProjectionSource.GAME
        elif season_projection is not None:
            projection, source = season_projection, ProjectionSource.SEASON
        else:
            projection, source = {}, ProjectionSource.OWN_AVERAGE
        if source is ProjectionSource.OWN_AVERAGE and history:
            mean = sum(history) / len(history)
            dist = GameDistribution(mean=mean, sd=shrunk_sd(history, mean, prior_cv))
        else:
            stat_sds = {
                stat: shrunk_sd(values, projection.get(stat, 0.0), BONUS_STAT_PRIOR_CV)
                for stat, values in stat_history.items()
            }
            dist = game_distribution(
                projection, rules.scoring, history=history, stat_sds=stat_sds,
                prior_cv=prior_cv, play_probability=plays,
            )  # fmt: skip
        out.append(UpcomingGame(game_id, tip, day, dist, source))
    return tuple(out), False
