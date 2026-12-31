"""Database tables (SQLAlchemy 2.0).

M0: users, leagues, encrypted platform credentials and the run log.
M1: players and the identity crosswalk, the NBA schedule, versioned league settings, teams,
daily rosters, matchups, transactions, projections and injury status changes.
M2: box scores, typed stat columns and read-path indexes (ADRs 0020, 0021).

Every table has row-level security enabled in its migration, with no policies. Our backend
connects as the table owner, which bypasses RLS, while Supabase's public Data API sees nothing.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from fantasy_helper.domain.stats import Stat, StatLine

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_N_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


# One REAL column per stat, not a JSONB blob: about half the bytes per row (ADR 0021), and
# typed. Column names avoid SQL keywords ("to") and leading digits ("3pm").
STAT_COLUMNS: dict[Stat, str] = {
    Stat.POINTS: "pts",
    Stat.REBOUNDS: "reb",
    Stat.OFFENSIVE_REBOUNDS: "oreb",
    Stat.DEFENSIVE_REBOUNDS: "dreb",
    Stat.ASSISTS: "ast",
    Stat.STEALS: "stl",
    Stat.BLOCKS: "blk",
    Stat.TURNOVERS: "tov",
    Stat.THREES_MADE: "fg3m",
    Stat.THREES_ATTEMPTED: "fg3a",
    Stat.FIELD_GOALS_MADE: "fgm",
    Stat.FIELD_GOALS_ATTEMPTED: "fga",
    Stat.FREE_THROWS_MADE: "ftm",
    Stat.FREE_THROWS_ATTEMPTED: "fta",
    Stat.PERSONAL_FOULS: "pf",
    Stat.DOUBLE_DOUBLES: "dd",
    Stat.TRIPLE_DOUBLES: "td",
    Stat.QUADRUPLE_DOUBLES: "qd",
    Stat.TECHNICAL_FOULS: "tf",
    Stat.FLAGRANT_FOULS: "ff",
    Stat.EJECTIONS: "ej",
    Stat.DISQUALIFICATIONS: "dq",
    Stat.MINUTES: "minutes",
}
if set(STAT_COLUMNS) != set(Stat):  # a new Stat needs a column (and a migration)
    raise RuntimeError("STAT_COLUMNS is missing a Stat")


class StatColumns:
    """Mixin: a nullable REAL per stat. NULL means the source didn't give that stat."""

    pts: Mapped[float | None] = mapped_column(REAL)
    reb: Mapped[float | None] = mapped_column(REAL)
    oreb: Mapped[float | None] = mapped_column(REAL)
    dreb: Mapped[float | None] = mapped_column(REAL)
    ast: Mapped[float | None] = mapped_column(REAL)
    stl: Mapped[float | None] = mapped_column(REAL)
    blk: Mapped[float | None] = mapped_column(REAL)
    tov: Mapped[float | None] = mapped_column(REAL)
    fg3m: Mapped[float | None] = mapped_column(REAL)
    fg3a: Mapped[float | None] = mapped_column(REAL)
    fgm: Mapped[float | None] = mapped_column(REAL)
    fga: Mapped[float | None] = mapped_column(REAL)
    ftm: Mapped[float | None] = mapped_column(REAL)
    fta: Mapped[float | None] = mapped_column(REAL)
    pf: Mapped[float | None] = mapped_column(REAL)
    dd: Mapped[float | None] = mapped_column(REAL)
    td: Mapped[float | None] = mapped_column(REAL)
    qd: Mapped[float | None] = mapped_column(REAL)
    tf: Mapped[float | None] = mapped_column(REAL)
    ff: Mapped[float | None] = mapped_column(REAL)
    ej: Mapped[float | None] = mapped_column(REAL)
    dq: Mapped[float | None] = mapped_column(REAL)
    minutes: Mapped[float | None] = mapped_column(REAL)


def stat_values(line: StatLine) -> dict[str, float]:
    """A StatLine as column values for an insert."""
    return {STAT_COLUMNS[stat]: value for stat, value in line.items()}


def stat_line(row: Any) -> StatLine:
    """The non-NULL stat columns of a row (ORM object or Core row) as a StatLine."""
    out: StatLine = {}
    for stat, column in STAT_COLUMNS.items():
        value = getattr(row, column)
        if value is not None:
            out[stat] = float(value)
    return out


class UserRow(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    email: Mapped[str] = mapped_column(Text, unique=True)
    display_name: Mapped[str] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    # Supabase Auth's id for this person, set the first time they sign in (ADR 0029). Emails
    # change; this doesn't, so once it is set only the id is looked at.
    auth_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, unique=True)
    created_at: Mapped[datetime] = _created_at()


class LeagueRow(Base):
    __tablename__ = "leagues"
    __table_args__ = (UniqueConstraint("user_id", "platform", "external_id", "season"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[str] = mapped_column(Text)
    external_id: Mapped[str] = mapped_column(Text)
    season: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(Text)
    my_team_external_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class PlatformCredentialRow(Base):
    """One user's login for one platform: ciphertext from storage.crypto, never plaintext."""

    __tablename__ = "platform_credentials"
    __table_args__ = (UniqueConstraint("user_id", "platform"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    platform: Mapped[str] = mapped_column(Text)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    key_version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RunRow(Base):
    __tablename__ = "runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    rows_loaded: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    model_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))
    errors: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    shipped_on_time: Mapped[bool | None] = mapped_column(Boolean)


# ----------------------------------------------------------------------------- M1: players


class PlayerRow(Base):
    """One canonical NBA player. Display fields come from ESPN when it knows the player."""

    __tablename__ = "players"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    full_name: Mapped[str] = mapped_column(Text)
    nba_team: Mapped[str | None] = mapped_column(Text)
    positions: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PlayerExternalIdRow(Base):
    """The crosswalk: one platform ID to one canonical player, and how the link was made."""

    __tablename__ = "player_external_ids"

    source: Mapped[str] = mapped_column(Text, primary_key=True)
    external_id: Mapped[str] = mapped_column(Text, primary_key=True)
    player_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("players.id", ondelete="CASCADE"), index=True
    )
    # primary | name_team | name_unique | override | unmatched
    match_method: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class NbaGameRow(Base):
    __tablename__ = "nba_games"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    season: Mapped[int] = mapped_column(Integer)
    espn_game_id: Mapped[str] = mapped_column(Text, unique=True)
    scoring_period: Mapped[int] = mapped_column(Integer, index=True)
    tip_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    home_team: Mapped[str] = mapped_column(Text)
    away_team: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ------------------------------------------------------------------------- M1: league data


class LeagueSettingsVersionRow(Base):
    """A league's rules, versioned: a new row only when the rules' content hash changes."""

    __tablename__ = "league_settings_versions"
    __table_args__ = (UniqueConstraint("league_id", "version"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    league_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("leagues.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(Text)
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB)
    unmapped_scoring: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class TeamRow(Base):
    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("league_id", "external_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class StandingsRow(Base):
    """A Sleeper team's season points once each week was scored. Kept because Sleeper only sends the
    current totals, and a week's true final is the difference between two weeks' (ADR 0069)."""

    __tablename__ = "standings"

    league_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("leagues.id", ondelete="CASCADE"), primary_key=True
    )
    team_external_id: Mapped[str] = mapped_column(Text, primary_key=True)
    week: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    points_for: Mapped[float] = mapped_column(Float)
    points_against: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RosterEntryRow(Base):
    """Who was on which team on a given day: one snapshot per league per day."""

    __tablename__ = "roster_entries"
    __table_args__ = (UniqueConstraint("league_id", "as_of", "player_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id", ondelete="CASCADE"))
    as_of: Mapped[date] = mapped_column(Date)
    team_external_id: Mapped[str] = mapped_column(Text)
    player_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("players.id"), index=True)
    slot: Mapped[str] = mapped_column(Text)
    acquired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acquisition_type: Mapped[str | None] = mapped_column(Text)


class MatchupRow(Base):
    __tablename__ = "matchups"
    __table_args__ = (UniqueConstraint("league_id", "external_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(Text)
    period: Mapped[int] = mapped_column(Integer)
    home_team: Mapped[str] = mapped_column(Text)
    away_team: Mapped[str | None] = mapped_column(Text)
    home_points: Mapped[float | None] = mapped_column(Float)
    away_points: Mapped[float | None] = mapped_column(Float)
    winner: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB)  # points by day / per player, per side
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TeamForecastRow(Base):
    """Each team's projected matchup total, one row a morning, for every matchup in a points
    league and not only the user's. Finished weeks are compared with these to learn how wide a
    forecast should be (ADR 0070). Never shown."""

    __tablename__ = "team_forecasts"

    league_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("leagues.id", ondelete="CASCADE"), primary_key=True
    )
    for_date: Mapped[date] = mapped_column(Date, primary_key=True)
    team_external_id: Mapped[str] = mapped_column(Text, primary_key=True)
    opponent_external_id: Mapped[str] = mapped_column(Text)
    period: Mapped[int] = mapped_column(Integer)
    points: Mapped[float] = mapped_column(Float)
    variance: Mapped[float] = mapped_column(Float)  # of the games alone, before any widening


class TransactionRow(Base):
    """Items keep each platform's own player IDs; identity resolves them when read, so a
    corrected crosswalk link never means rewriting transaction history."""

    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("league_id", "external_id"),
        Index("ix_transactions_league_id_proposed_at", "league_id", "proposed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    team_external_id: Mapped[str | None] = mapped_column(Text)
    proposed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scoring_period: Mapped[int | None] = mapped_column(Integer)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ------------------------------------------------------------- M1: projections and injuries


class ProjectionSnapshotRow(Base):
    """One provider's projections as pulled at one moment. `raw_key` points at the raw
    payload it was loaded from: one snapshot per payload. Backed up, because calls and fact
    sheets name snapshots by id; its rows are not, and reload under the same id (ADR 0031)."""

    __tablename__ = "projection_snapshots"
    __table_args__ = (
        # "The latest pull of each provider and scope" is an index lookup (ADR 0020).
        Index("ix_projection_snapshots_provider_scope_pulled_at", "provider", "scope", "pulled_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    provider: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text)
    season: Mapped[int] = mapped_column(Integer)
    period: Mapped[str | None] = mapped_column(Text)
    pulled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    raw_key: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = _created_at()


class ProjectionValueRow(StatColumns, Base):
    """One player's per-game projection in one snapshot (or for one game, with game_date)."""

    __tablename__ = "projection_rows"
    __table_args__ = (
        # "These players in that pull" stays an index lookup however much history piles up.
        Index("ix_projection_rows_snapshot_id_player_id", "snapshot_id", "player_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projection_snapshots.id", ondelete="CASCADE")
    )
    player_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("players.id"), index=True)
    game_date: Mapped[date | None] = mapped_column(Date)
    games: Mapped[float | None] = mapped_column(Float)


class InjuryObservationRow(Base):
    """Injury status changes only: a row is written when a player's status (or note) differs
    from the last one recorded for that provider. These become timeline-graph markers."""

    __tablename__ = "injury_observations"
    __table_args__ = (
        Index(
            "ix_injury_observations_player_id_provider_observed_at",
            "player_id", "provider", "observed_at",
        ),
    )  # fmt: skip

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    player_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("players.id"))
    provider: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    raw_key: Mapped[str | None] = mapped_column(Text)


class PlayerNewsRow(Base):
    """What a provider wrote about a player, one row a note (ADR 0058). Corrected in place when the
    provider corrects it; every answer as fetched is in the raw store. The text is a stranger's:
    data to quote, never instructions, and never a source of numbers."""

    __tablename__ = "player_news"
    __table_args__ = (Index("ix_player_news_player_id_published_at", "player_id", "published_at"),)

    provider: Mapped[str] = mapped_column(Text, primary_key=True)
    external_id: Mapped[str] = mapped_column(Text, primary_key=True)  # the provider's own
    player_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("players.id"))
    season: Mapped[int] = mapped_column(Integer)
    headline: Mapped[str] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    modified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # when we fetched it


# ------------------------------------------------------------------------------ M2: box scores


class PlayerGameStatRow(StatColumns, Base):
    """One player's line in one NBA game (a box score row). A game he sat out is a row with
    `played` false and no stats, so availability is data too. Stat corrections overwrite."""

    __tablename__ = "player_game_stats"
    __table_args__ = (Index("ix_player_game_stats_player_id_game_date", "player_id", "game_date"),)

    player_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("players.id"), primary_key=True)
    game_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nba_games.id"), primary_key=True)
    season: Mapped[int] = mapped_column(Integer)
    game_date: Mapped[date] = mapped_column(Date, index=True)  # the tip's local date (ET)
    scoring_period: Mapped[int] = mapped_column(Integer)
    team: Mapped[str | None] = mapped_column(Text)
    played: Mapped[bool] = mapped_column(Boolean)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RawLoadRow(Base):
    """Raw payloads already loaded, so ingest loads each payload once: box scores, whose rows
    don't keep their raw key, and projection pulls, including ones that held no rows (ADR 0031)."""

    __tablename__ = "raw_loads"

    raw_key: Mapped[str] = mapped_column(Text, primary_key=True)
    dataset: Mapped[str] = mapped_column(Text)
    rows: Mapped[int] = mapped_column(Integer)
    loaded_at: Mapped[datetime] = _created_at()


# ------------------------------------------------------------------------- M2: the registry


class RecommendationRow(Base):
    """Every call the app makes, logged before tip-off and never edited (ADR 0005). A database
    trigger rejects UPDATE and DELETE; grades go in their own table (M6). `dedupe_key` makes
    logging the same call twice (a rerun) a no-op, never an edit."""

    __tablename__ = "recommendations"
    __table_args__ = (
        UniqueConstraint("league_id", "dedupe_key"),
        Index("ix_recommendations_league_id_created_at", "league_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    platform: Mapped[str] = mapped_column(Text)
    format: Mapped[str] = mapped_column(Text)
    call_type: Mapped[str] = mapped_column(Text)
    dedupe_key: Mapped[str] = mapped_column(Text)
    claim: Mapped[dict[str, Any]] = mapped_column(JSONB)
    baseline_call: Mapped[dict[str, Any]] = mapped_column(JSONB)
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONB)
    producer: Mapped[dict[str, Any]] = mapped_column(JSONB)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB)
    expected_value: Mapped[float] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float)
    outcome_window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    outcome_window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    first_tip_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    is_shadow: Mapped[bool] = mapped_column(Boolean)


# ------------------------------------------------------------------ M3: reports (ADR 0026)


class ReportRow(Base):
    """The daily and weekly reports the scheduled runs build: one per league, kind and date,
    replaced when a run repeats. The cards are derived from calls in the registry, which is
    never edited, so a report is rebuildable. The API reads the latest with one indexed query."""

    __tablename__ = "reports"
    __table_args__ = (
        UniqueConstraint("league_id", "kind", "for_date"),
        Index("ix_reports_user_id_kind_for_date", "user_id", "kind", "for_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(Text)
    for_date: Mapped[date] = mapped_column(Date)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    engine_only: Mapped[bool] = mapped_column(Boolean)
    cards: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    # What the league's main screen draws (`domain.screens.LeagueScreen`, ADR 0054): read whole,
    # with the cards. NULL for weekly reports, older ones, and a screen that couldn't be built.
    screen: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # Daily reports: the week the chance to win was worked out from (`pipeline.what_if`, ADR 0064).
    # Never sent to the phone, and deferred so that opening the app doesn't read it.
    saved_week: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), deferred=True
    )
    # When the push announcing this report was accepted by a device's push service (ADR 0030).
    # Set after the report is committed, once per user, kind and date: a rerun finds it set and
    # stays quiet. A report is replaced on a rerun but this is never reset.
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ------------------------------------------------------------------- M3: locks (ADR 0034)


class GameLockRow(Base):
    """A game the user says they locked in a lock-in league: his own tap in the app, because the
    platform doesn't show locks. Data the user makes, not a call (the registry is never edited,
    ADR 0005): it can be undone, and it's backed up. `recommendation_id` is the lock-or-pass call
    for this player and game, if one was logged, so a later grade can tell a followed call from
    an ignored one."""

    __tablename__ = "game_locks"
    __table_args__ = (
        UniqueConstraint("league_id", "player_id", "game_id"),
        Index("ix_game_locks_user_id_locked_at", "user_id", "locked_at"),
        Index("ix_game_locks_league_id_locked_at", "league_id", "locked_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id", ondelete="CASCADE"))
    player_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("players.id"))
    game_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nba_games.id"))
    recommendation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("recommendations.id"))
    locked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ------------------------------------------------------------- M2: read models (ADR 0020)


class FactSheetRow(Base):
    """Every FactSheet built, append-only: the replay unit for evals and shadow runs."""

    __tablename__ = "fact_sheets"
    __table_args__ = (
        UniqueConstraint("league_id", "kind", "content_hash"),
        Index("ix_fact_sheets_league_id_as_of", "league_id", "as_of"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(Text)
    week: Mapped[int] = mapped_column(Integer)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str] = mapped_column(Text)
    sheet: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()


class LeaguePlayerValueRow(Base):
    """The hot read model: each relevant player's value in one league right now, replaced on
    every weekly run (a rebuildable cache, not evidence)."""

    __tablename__ = "league_player_values"

    league_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("leagues.id", ondelete="CASCADE"), primary_key=True
    )
    player_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("players.id"), primary_key=True)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    team_external_id: Mapped[str | None] = mapped_column(Text)  # None for a free agent
    slot: Mapped[str] = mapped_column(Text)
    games_left: Mapped[int] = mapped_column(Integer)
    startable_left: Mapped[int] = mapped_column(Integer)
    per_game: Mapped[float] = mapped_column(REAL)
    value_over_replacement: Mapped[float | None] = mapped_column(REAL)


# --------------------------------------------------------- M3 part 3: push (ADR 0029)


class PushSubscriptionRow(Base):
    """One device's Web Push subscription. The endpoint is unique per device, so a device that
    signs in as someone else is re-registered to them rather than duplicated."""

    __tablename__ = "push_subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    p256dh: Mapped[str] = mapped_column(Text)
    auth: Mapped[str] = mapped_column(Text)
    user_agent: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ------------------------------------------------------------ the user's takes (ADR 0013)


class TakeRow(Base):
    """One of the user's opinions about a player, never edited: a trigger refuses any UPDATE
    except moving it to another player id (`players.merge`), and any DELETE except the one that
    comes with deleting the user. Changing one's mind saves a new take that points at the old one.

    The composite foreign key keeps a replacement with the same user and the same player. It is
    deferred to the commit because a restore loads rows in id order, a replacement possibly
    before the take it replaces."""

    __tablename__ = "takes"
    __table_args__ = (
        UniqueConstraint("id", "user_id", "player_id"),  # what the foreign key below points at
        UniqueConstraint("supersedes_id"),  # a take is replaced at most once
        ForeignKeyConstraint(
            ["supersedes_id", "user_id", "player_id"],
            ["takes.id", "takes.user_id", "takes.player_id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        Index("ix_takes_user_id_created_at", "user_id", "created_at"),
        CheckConstraint("direction IN ('beat', 'trail')", name="direction_known"),
        CheckConstraint("horizon_days IN (7, 14, 30)", name="horizon_known"),
        CheckConstraint("num_nonnulls(horizon_days, season) = 1", name="days_or_season"),
        CheckConstraint("conviction BETWEEN 1 AND 5", name="conviction_one_to_five"),
        CheckConstraint("char_length(text) BETWEEN 1 AND 1000", name="text_length"),
        CheckConstraint("supersedes_id <> id", name="not_its_own_replacement"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    player_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("players.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    direction: Mapped[str | None] = mapped_column(Text)  # none: words only, not gradable
    horizon_days: Mapped[int | None] = mapped_column(Integer)
    season: Mapped[int | None] = mapped_column(Integer)  # held for the rest of it, not for days
    conviction: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)


# ------------------------------------------------------ M4: the AI's attempt log (ADR 0047)


class BrainAttemptRow(Base):
    """One paid (or refused) model attempt, saved right after it ends and never edited: a
    database trigger rejects UPDATE and DELETE. It is what the $1 limit across reruns adds up,
    what `runs.model_cost_usd` totals, and where an accepted draft is kept so a rerun reuses it
    instead of paying again (ADR 0047).

    `app_run_id` is the app run the attempt belongs to. It is not a foreign key: `runs` rows are
    written only when a run ends, and a preview has no `runs` row at all."""

    __tablename__ = "brain_attempts"
    __table_args__ = (
        Index(
            "ix_brain_attempts_league_id_report_kind_report_date",
            "league_id",
            "report_kind",
            "report_date",
        ),
        CheckConstraint("attempt_number >= 1", name="attempt_number_positive"),
        CheckConstraint("cost_usd >= 0", name="cost_not_negative"),
        CheckConstraint("draft IS NULL OR outcome = 'ok'", name="draft_only_when_ok"),
        # never JSON null, so a backup restores a missing draft exactly (SQL NULL either way)
        CheckConstraint("draft IS NULL OR jsonb_typeof(draft) = 'object'", name="draft_is_object"),
        CheckConstraint("purpose IN ('report', 'preview', 'pick', 'chat')", name="purpose_known"),
        CheckConstraint(
            "num_nulls(report_kind, fact_sheet_id) = CASE purpose WHEN 'chat' THEN 2 ELSE 0 END",
            name="only_a_chat_has_no_sheet",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    app_run_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id"))
    purpose: Mapped[str] = mapped_column(Text)  # `AttemptPurpose`
    report_kind: Mapped[str | None] = mapped_column(Text)  # NULL: a chat (ADR 0071)
    report_date: Mapped[date] = mapped_column(Date)
    fact_sheet_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("fact_sheets.id"))
    sheet_hash: Mapped[str] = mapped_column(Text)
    attempt_number: Mapped[int] = mapped_column(Integer)
    setup: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    effort: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    trace_id: Mapped[uuid.UUID] = mapped_column(Uuid)  # the gateway attempt's id, in LangSmith
    request_id: Mapped[str | None] = mapped_column(Text)  # the provider's, when it answered
    outcome: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)  # None: usage unknown
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_write_5m_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_write_1h_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    cost_is_estimate: Mapped[bool] = mapped_column(Boolean)
    draft: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True)  # SQL NULL, never JSON null: only an accepted draft
    )
    # ADR 0055. NULL on attempts saved before migration 0012.
    rules_version: Mapped[str | None] = mapped_column(Text)  # the guardrails in force
    # Problems by kind, {} when it passed. NULL: no answer was checked.
    rejections: Mapped[dict[str, int] | None] = mapped_column(JSONB(none_as_null=True))


# ------------------------------------------------------------ M4b: the chat (ADR 0071)


class ChatTurnRow(Base):
    """One message to Carter and what came of it. A trigger refuses to change the message, a
    question or first call once it's saved, or anything once the turn is over, so the first call
    stays as it was made. Rows go only when their user or league does.

    `question`, `own_call` and `reply` are `domain.chat`'s shapes, read and written whole. A turn
    that goes on about a subject points at the turn that raised it, which holds the question."""

    __tablename__ = "chat_turns"
    __table_args__ = (
        UniqueConstraint("id", "user_id", "league_id"),  # what the foreign key below points at
        ForeignKeyConstraint(
            ["topic_id", "user_id", "league_id"],
            ["chat_turns.id", "chat_turns.user_id", "chat_turns.league_id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        Index("ix_chat_turns_user_id_league_id_created_at", "user_id", "league_id", "created_at"),
        # One message at a time: two at once could each fit under the spending limit.
        Index(
            "uq_chat_turns_one_open", "user_id", unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        CheckConstraint(
            "status IN ('open', 'answered', 'asked_back', 'facts_only', 'over_limit', 'failed')",
            name="status_known",
        ),
        CheckConstraint("char_length(message) BETWEEN 1 AND 2000", name="message_length"),
        CheckConstraint("(status = 'open') = (answered_at IS NULL)", name="over_when_answered"),
        CheckConstraint("status <> 'answered' OR reply IS NOT NULL", name="answered_has_reply"),
    )  # fmt: skip

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)  # made by the app: a retry's too
    topic_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("leagues.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    question: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    own_call: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    reply: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    note: Mapped[str | None] = mapped_column(Text)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
