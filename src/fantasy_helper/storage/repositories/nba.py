"""League-independent NBA data: the schedule, box scores, projection snapshots and injury
status changes."""

import uuid
from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta
from uuid import UUID

from sqlalchemy import func, insert, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from fantasy_helper.domain.calendar import (
    ALL_STAR_MONTHS,
    NBA_TIMEZONE,
    MatchupCalendar,
    espn_calendar,
    nba_game_date,
)
from fantasy_helper.domain.league import Platform
from fantasy_helper.domain.projections import InjuryStatus, ProjectionScope, Provider
from fantasy_helper.domain.records import (
    GameLogRecord,
    InjuryRecord,
    ProjectionRecord,
    ScheduledGameRecord,
)
from fantasy_helper.storage.tables import (
    STAT_COLUMNS,
    InjuryObservationRow,
    NbaGameRow,
    PlayerGameStatRow,
    ProjectionSnapshotRow,
    ProjectionValueRow,
    stat_values,
)

_NO_STATS = dict.fromkeys(STAT_COLUMNS.values())
# A multi-row INSERT binds every value as a parameter, and Postgres allows 65,535 per statement.
# Box score rows have 26 columns, so 1,000 rows (26,000 parameters) per statement.
GAME_LOG_CHUNK = 1000


def upsert_games(session: Session, season: int, games: list[ScheduledGameRecord]) -> int:
    """Tip times move (postponements, flexed national games), so existing games are updated."""
    if not games:
        return 0
    stmt = pg_insert(NbaGameRow).values(
        [
            {"id": uuid.uuid4(), "season": season, "espn_game_id": g.external_id,
             "scoring_period": g.scoring_period, "tip_utc": g.tip_utc,
             "home_team": g.home_team, "away_team": g.away_team}
            for g in games
        ]
    )  # fmt: skip
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["espn_game_id"],
            set_={
                col: stmt.excluded[col]
                for col in ("season", "scoring_period", "tip_utc", "home_team", "away_team")
            }
            | {"updated_at": func.now()},
        )
    )
    return len(games)


def game_index(session: Session, season: int) -> dict[str, tuple[UUID, date]]:
    """ESPN game ID -> (our game ID, the game's date in Eastern time), for one season."""
    rows = session.execute(
        select(NbaGameRow.espn_game_id, NbaGameRow.id, NbaGameRow.tip_utc).where(
            NbaGameRow.season == season
        )
    )
    return {espn_id: (game_id, nba_game_date(tip)) for espn_id, game_id, tip in rows}


def upsert_game_logs(session: Session, rows: list[tuple[GameLogRecord, UUID, UUID, date]]) -> int:
    """Box score rows as (record, player ID, game ID, game date). Re-loading a game overwrites
    it, so a later stat correction wins. Returns how many rows were inserted or changed.

    A row that is already stored with the same values is left alone. Every daily payload holds the
    whole season, so rewriting each row each time would leave a dead copy of it behind: on
    2026-11-15 that had made an 11,000-row table 14 MB instead of about 2 MB."""
    if not rows:
        return 0
    values = {
        (player_id, game_id): {
            "player_id": player_id, "game_id": game_id, "season": r.season,
            "game_date": game_date, "scoring_period": r.scoring_period, "team": r.team,
            "played": r.played,
        } | _NO_STATS | stat_values(r.stats)
        for r, player_id, game_id, game_date in rows
    }  # fmt: skip
    updated = ["season", "game_date", "scoring_period", "team", "played", *STAT_COLUMNS.values()]
    batch = list(values.values())
    changed = 0
    for start in range(0, len(batch), GAME_LOG_CHUNK):
        stmt = pg_insert(PlayerGameStatRow).values(batch[start : start + GAME_LOG_CHUNK])
        result = session.execute(
            stmt.on_conflict_do_update(
                index_elements=["player_id", "game_id"],
                set_={col: stmt.excluded[col] for col in updated} | {"updated_at": func.now()},
                # IS DISTINCT FROM, not <>: a stat that is NULL on one side and a number on the
                # other counts as a change, and NULL against NULL doesn't.
                where=or_(
                    *(
                        PlayerGameStatRow.__table__.c[col].is_distinct_from(stmt.excluded[col])
                        for col in updated
                    )
                ),
            ).returning(PlayerGameStatRow.player_id)  # RETURNING counts what was written
        )
        changed += len(result.all())
    return changed


def snapshot_keys_with_rows(session: Session) -> set[str]:
    """The raw keys of the snapshots that hold their projections. A snapshot restored from a
    backup has its id but none of its rows until ingest reloads them (ADR 0031)."""
    has_rows = select(ProjectionValueRow.id).where(
        ProjectionValueRow.snapshot_id == ProjectionSnapshotRow.id
    )
    return set(session.scalars(select(ProjectionSnapshotRow.raw_key).where(has_rows.exists())))


def load_projections(
    session: Session,
    *,
    provider: Provider,
    scope: ProjectionScope,
    season: int,
    period: str | None,
    pulled_at: datetime,
    raw_key: str,
    rows: list[tuple[ProjectionRecord, UUID]],
) -> int:
    """Store one raw snapshot's projections, once. Returns rows written (0 if already loaded).

    A snapshot that is already there without its rows (restored from a backup, ADR 0031) keeps its
    id, because calls and fact sheets name it, and gets its rows back under that id."""
    snapshot_id = session.scalar(
        select(ProjectionSnapshotRow.id).where(ProjectionSnapshotRow.raw_key == raw_key)
    )
    if snapshot_id is None:
        snapshot_id = uuid.uuid4()
        session.add(
            ProjectionSnapshotRow(
                id=snapshot_id, provider=provider.value, scope=scope.value, season=season,
                period=period, pulled_at=pulled_at, raw_key=raw_key,
            )
        )  # fmt: skip
        session.flush()
    elif session.scalar(
        select(ProjectionValueRow.id).where(ProjectionValueRow.snapshot_id == snapshot_id).limit(1)
    ):
        return 0
    unique = {(player_id, r.game_date): (r, player_id) for r, player_id in rows}
    if unique:
        session.execute(
            insert(ProjectionValueRow),
            [
                {"snapshot_id": snapshot_id, "player_id": player_id, "game_date": r.game_date,
                 "games": r.games} | _NO_STATS | stat_values(r.per_game)
                for r, player_id in unique.values()
            ],
        )  # fmt: skip
    return len(unique)


def latest_injury_observed_at(session: Session, provider: Provider) -> datetime | None:
    return session.scalar(
        select(func.max(InjuryObservationRow.observed_at)).where(
            InjuryObservationRow.provider == provider.value
        )
    )


def record_injury_changes(
    session: Session,
    *,
    provider: Provider,
    observed_at: datetime,
    raw_key: str,
    observations: list[tuple[InjuryRecord, UUID]],
) -> int:
    """Write a row only where status or note differs from the player's latest for this provider.

    A player seen for the first time is recorded only if not ACTIVE, so the log holds real
    events rather than one 'active' row per player.
    """
    latest_per_player = (
        select(
            InjuryObservationRow.player_id,
            InjuryObservationRow.status,
            InjuryObservationRow.note,
            func.row_number()
            .over(
                partition_by=InjuryObservationRow.player_id,
                order_by=InjuryObservationRow.observed_at.desc(),
            )
            .label("rank"),
        )
        .where(InjuryObservationRow.provider == provider.value)
        .subquery()
    )
    current = {
        pid: (status, note)
        for pid, status, note, _ in session.execute(
            select(latest_per_player).where(latest_per_player.c.rank == 1)
        )
    }
    changes = []
    for record, player_id in observations:
        before = current.get(player_id)
        after = (record.status.value, record.note)
        if before == after or (before is None and record.status is InjuryStatus.ACTIVE):
            continue
        current[player_id] = after
        changes.append(
            {"player_id": player_id, "provider": provider.value, "status": record.status.value,
             "note": record.note, "observed_at": observed_at, "raw_key": raw_key}
        )  # fmt: skip
    if changes:
        session.execute(insert(InjuryObservationRow), changes)
    return len(changes)


# ------------------------------------------------------------------------------- reading


def season_start(session: Session, season: int) -> date | None:
    """Opening night: the first game's date in Eastern time."""
    tip = session.scalar(select(func.min(NbaGameRow.tip_utc)).where(NbaGameRow.season == season))
    return nba_game_date(tip) if tip is not None else None


def season_under_way(session: Session, now: datetime) -> int | None:
    """The season of the next game to tip. None once the last one has, or with no schedule."""
    return session.scalar(
        select(NbaGameRow.season).where(NbaGameRow.tip_utc > now).order_by(NbaGameRow.tip_utc)
        .limit(1)
    )  # fmt: skip


def season_last_tip(session: Session, season: int) -> datetime | None:
    """The last scheduled game's tip-off. None before the schedule is loaded."""
    return session.scalar(select(func.max(NbaGameRow.tip_utc)).where(NbaGameRow.season == season))


def matchup_calendar(session: Session, season: int, platform: Platform) -> MatchupCalendar | None:
    """The platform's matchup weeks. None before the schedule is loaded."""
    opening = season_start(session, season)
    if opening is None or platform is not Platform.ESPN:
        return None if opening is None else MatchupCalendar(opening)
    start = date(season, ALL_STAR_MONTHS[0], 1)
    end = date(season, ALL_STAR_MONTHS[-1], 31)
    games = games_between(session, season, start, end)
    return espn_calendar(opening, (day for _, _, day, _, _ in games))


def _tip_window(first: date, last: date) -> tuple[datetime, datetime]:
    """UTC bounds of the Eastern days first..last: games are dated by their Eastern tip."""
    start = datetime.combine(first, time(0), NBA_TIMEZONE)
    end = datetime.combine(last + timedelta(days=1), time(0), NBA_TIMEZONE)
    return start, end


def team_games(
    session: Session, season: int, team: str, first: date, last: date
) -> list[tuple[UUID, datetime, date]]:
    """(game ID, tip UTC, game date) for one team's games between two dates, in order."""
    start, end = _tip_window(first, last)
    rows = session.execute(
        select(NbaGameRow.id, NbaGameRow.tip_utc)
        .where(
            NbaGameRow.season == season,
            (NbaGameRow.home_team == team) | (NbaGameRow.away_team == team),
            NbaGameRow.tip_utc >= start,
            NbaGameRow.tip_utc < end,
        )
        .order_by(NbaGameRow.tip_utc)
    )
    return [(game_id, tip, nba_game_date(tip)) for game_id, tip in rows]


def box_scores(
    session: Session, season: int, player_ids: Sequence[UUID] | None = None
) -> list[PlayerGameStatRow]:
    """Box score rows for a season, for some players or (None) everyone. One truth for every
    league (ADR 0022)."""
    query = select(PlayerGameStatRow).where(PlayerGameStatRow.season == season)
    if player_ids is not None:
        query = query.where(PlayerGameStatRow.player_id.in_(player_ids))
    return list(session.scalars(query.order_by(PlayerGameStatRow.game_date)))


def box_scores_mark(session: Session, season: int) -> str:
    """Changes whenever the season's box scores do, and costs one short row to read."""
    count, newest = session.execute(
        select(func.count(), func.max(PlayerGameStatRow.updated_at)).where(
            PlayerGameStatRow.season == season
        )
    ).one()
    return f"{count} {newest.isoformat() if newest else 'none'}"


def games_of(session: Session, day: date, player_ids: Sequence[UUID]) -> dict[UUID, UUID]:
    """Player -> the game his box score row for that day belongs to, whether he played or sat."""
    rows = session.execute(
        select(PlayerGameStatRow.player_id, PlayerGameStatRow.game_id).where(
            PlayerGameStatRow.game_date == day, PlayerGameStatRow.player_id.in_(player_ids)
        )
    )
    return {pid: game for pid, game in rows}


def played_before(session: Session, season: int, day: date) -> set[UUID]:
    """Everyone with a game played this season before that day."""
    return set(
        session.scalars(
            select(PlayerGameStatRow.player_id)
            .where(
                PlayerGameStatRow.season == season,
                PlayerGameStatRow.played,
                PlayerGameStatRow.game_date < day,
            )
            .distinct()
        )
    )


def latest_projection_snapshot(
    session: Session,
    provider: Provider,
    scope: ProjectionScope,
    period: str | None,
    as_of: datetime,
) -> UUID | None:
    query = select(ProjectionSnapshotRow.id).where(
        ProjectionSnapshotRow.provider == provider.value,
        ProjectionSnapshotRow.scope == scope.value,
        ProjectionSnapshotRow.pulled_at <= as_of,
    )
    if period is not None:
        query = query.where(ProjectionSnapshotRow.period == period)
    return session.scalar(query.order_by(ProjectionSnapshotRow.pulled_at.desc()).limit(1))


def projection_rows(
    session: Session, snapshot_id: UUID, player_ids: Sequence[UUID]
) -> list[ProjectionValueRow]:
    return list(
        session.scalars(
            select(ProjectionValueRow).where(
                ProjectionValueRow.snapshot_id == snapshot_id,
                ProjectionValueRow.player_id.in_(player_ids),
            )
        )
    )


def games_between(
    session: Session, season: int, first: date, last: date
) -> list[tuple[UUID, datetime, date, str, str]]:
    """(game ID, tip UTC, game date ET, home, away) for every game between two dates."""
    start, end = _tip_window(first, last)
    rows = session.execute(
        select(NbaGameRow.id, NbaGameRow.tip_utc, NbaGameRow.home_team, NbaGameRow.away_team)
        .where(NbaGameRow.season == season, NbaGameRow.tip_utc >= start, NbaGameRow.tip_utc < end)
        .order_by(NbaGameRow.tip_utc)
    )
    return [(gid, tip, nba_game_date(tip), home, away) for gid, tip, home, away in rows]


def projected_players(session: Session, snapshot_ids: Sequence[UUID]) -> set[UUID]:
    """Players with a row in any of these projection snapshots."""
    if not snapshot_ids:
        return set()
    return set(
        session.scalars(
            select(ProjectionValueRow.player_id)
            .where(ProjectionValueRow.snapshot_id.in_(snapshot_ids))
            .distinct()
        )
    )


def latest_injury_status(
    session: Session, player_ids: Iterable[UUID], *, as_of: datetime | None = None
) -> dict[UUID, str]:
    """Each player's most recent injury status, from whichever provider reported last. With
    `as_of`, the status as it stood then (what was known before a game, not after it)."""
    found = latest_injuries(session, player_ids, as_of=as_of)
    return {pid: status for pid, (status, _) in found.items()}


def latest_injuries(
    session: Session, player_ids: Iterable[UUID], *, as_of: datetime | None = None
) -> dict[UUID, tuple[str, str | None]]:
    """The same, with the provider's note (what is hurt), when it gave one."""
    ids = list(player_ids)
    if not ids:
        return {}
    query = select(
        InjuryObservationRow.player_id, InjuryObservationRow.status, InjuryObservationRow.note
    ).where(InjuryObservationRow.player_id.in_(ids))
    if as_of is not None:
        query = query.where(InjuryObservationRow.observed_at <= as_of)
    rows = session.execute(
        query.order_by(InjuryObservationRow.player_id, InjuryObservationRow.observed_at.desc()).ext(
            distinct_on(InjuryObservationRow.player_id)
        )
    )
    return {pid: (status, note) for pid, status, note in rows}
