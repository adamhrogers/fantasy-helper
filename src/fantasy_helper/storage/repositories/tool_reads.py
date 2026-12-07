"""The reads behind the read-only tool server (M4 A7, ADR 0049): one statement per tool call.

Every function here runs exactly one SELECT, so a tool call costs one database round trip however
many players it asks about (ADR 0020). None of them writes. The tool server also runs them inside a
read-only transaction, so a write would be refused by Postgres even if one were added by mistake.

They return plain rows; the tool server (`mcp_server`) shapes, rounds and caps them.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, literal, select, true
from sqlalchemy.orm import Session

from fantasy_helper.domain.facts import SheetKind
from fantasy_helper.domain.stats import StatLine
from fantasy_helper.storage.tables import (
    STAT_COLUMNS,
    FactSheetRow,
    InjuryObservationRow,
    LeaguePlayerValueRow,
    PlayerGameStatRow,
    PlayerRow,
    RecommendationRow,
    RosterEntryRow,
    TeamRow,
    stat_line,
)


@dataclass(frozen=True)
class PlayerName:
    id: UUID
    full_name: str
    nba_team: str | None
    positions: tuple[str, ...]


@dataclass(frozen=True)
class Injury:
    status: str
    note: str | None
    observed_at: datetime


@dataclass(frozen=True)
class LeagueValue:
    """The weekly run's value for one player in one league (`league_player_values`)."""

    slot: str
    games_left: int
    startable_left: int
    per_game: float
    value_over_replacement: float | None
    as_of: datetime


@dataclass(frozen=True)
class RecentGame:
    game_date: date
    played: bool
    line: StatLine


@dataclass(frozen=True)
class PlayerCardRow:
    player: PlayerName
    # The team holding him in the league's latest saved rosters; None: a free agent there.
    team_external_id: str | None
    team_name: str | None
    roster_slot: str | None
    value: LeagueValue | None  # None: the weekly run didn't value him in this league
    injury: Injury | None  # the latest status any provider reported; None: never reported
    recent: tuple[RecentGame, ...]  # newest first


@dataclass(frozen=True)
class FreeAgentRow:
    player: PlayerName
    value: LeagueValue
    injury: Injury | None


@dataclass(frozen=True)
class CallRow:
    id: UUID
    created_at: datetime
    call_type: str
    claim: dict[str, Any]
    expected_value: float
    confidence: float
    agent_setup: str
    first_tip_utc: datetime


def all_player_names(session: Session) -> list[PlayerName]:
    """Every canonical player's name, team and positions: one query over a table of about a
    thousand short rows. Names are matched in Python with the same normalization identity uses,
    because accents and suffixes ("Jokić", "Jr.") can't be matched by an index without a
    Postgres extension."""
    rows = session.execute(
        select(PlayerRow.id, PlayerRow.full_name, PlayerRow.nba_team, PlayerRow.positions)
    ).all()
    return [PlayerName(r.id, r.full_name, r.nba_team, tuple(r.positions or ())) for r in rows]


def _latest_injury() -> Any:
    """The newest injury observation for the outer query's player, from any provider."""
    return (
        select(
            InjuryObservationRow.status.label("injury_status"),
            InjuryObservationRow.note.label("injury_note"),
            InjuryObservationRow.observed_at.label("injury_at"),
        )
        .where(InjuryObservationRow.player_id == PlayerRow.id)
        .order_by(InjuryObservationRow.observed_at.desc())
        .limit(1)
        .lateral("injury")
    )


def _latest_roster_day(league_id: UUID) -> Any:
    return (
        select(func.max(RosterEntryRow.as_of))
        .where(RosterEntryRow.league_id == league_id)
        .scalar_subquery()
    )


def _value(row: Any) -> LeagueValue | None:
    if row.lpv_slot is None:
        return None
    return LeagueValue(
        slot=row.lpv_slot,
        games_left=row.games_left,
        startable_left=row.startable_left,
        per_game=float(row.per_game),
        value_over_replacement=(
            None if row.value_over_replacement is None else float(row.value_over_replacement)
        ),
        as_of=row.lpv_as_of,
    )


def _injury(row: Any) -> Injury | None:
    if row.injury_status is None:
        return None
    return Injury(row.injury_status, row.injury_note, row.injury_at)


def _name(row: Any) -> PlayerName:
    return PlayerName(row.id, row.full_name, row.nba_team, tuple(row.positions or ()))


def player_cards(
    session: Session, league_id: UUID, player_ids: Sequence[UUID], *, recent_games: int
) -> list[PlayerCardRow]:
    """Each player's card in one league, in one statement: who holds him (the latest saved
    rosters), the weekly run's value, the latest injury status and his last few box scores.
    Players the database doesn't know are left out."""
    if not player_ids:
        return []
    lpv = LeaguePlayerValueRow
    roster = (
        select(RosterEntryRow.team_external_id, RosterEntryRow.slot.label("roster_slot"))
        .where(
            RosterEntryRow.league_id == league_id,
            RosterEntryRow.player_id == PlayerRow.id,
            RosterEntryRow.as_of == _latest_roster_day(league_id),
        )
        .limit(1)
        .lateral("roster")
    )
    games = (
        select(
            PlayerGameStatRow.game_date,
            PlayerGameStatRow.played,
            *(getattr(PlayerGameStatRow, column) for column in STAT_COLUMNS.values()),
        )
        .where(PlayerGameStatRow.player_id == PlayerRow.id)
        .order_by(PlayerGameStatRow.game_date.desc())
        .limit(recent_games)
        .lateral("games")
    )
    injury = _latest_injury()
    stmt = (
        select(
            PlayerRow.id,
            PlayerRow.full_name,
            PlayerRow.nba_team,
            PlayerRow.positions,
            roster.c.team_external_id,
            roster.c.roster_slot,
            TeamRow.name.label("team_name"),
            lpv.slot.label("lpv_slot"),
            lpv.games_left,
            lpv.startable_left,
            lpv.per_game,
            lpv.value_over_replacement,
            lpv.as_of.label("lpv_as_of"),
            injury,
            games,
        )
        .select_from(PlayerRow)
        .outerjoin(roster, true())
        .outerjoin(
            TeamRow,
            and_(TeamRow.league_id == league_id, TeamRow.external_id == roster.c.team_external_id),
        )
        .outerjoin(lpv, and_(lpv.league_id == league_id, lpv.player_id == PlayerRow.id))
        .outerjoin(injury, true())
        .outerjoin(games, true())
        .where(PlayerRow.id.in_(list(player_ids)))
        .order_by(PlayerRow.id, games.c.game_date.desc())
    )
    cards: dict[UUID, PlayerCardRow] = {}
    recent: dict[UUID, list[RecentGame]] = {}
    for row in session.execute(stmt):
        if row.id not in cards:
            cards[row.id] = PlayerCardRow(
                player=_name(row),
                team_external_id=row.team_external_id,
                team_name=row.team_name,
                roster_slot=row.roster_slot,
                value=_value(row),
                injury=_injury(row),
                recent=(),
            )
            recent[row.id] = []
        if row.game_date is not None:
            recent[row.id].append(RecentGame(row.game_date, row.played, stat_line(row)))
    order = {pid: i for i, pid in enumerate(player_ids)}
    return [
        PlayerCardRow(**{**card.__dict__, "recent": tuple(recent[pid])})
        for pid, card in sorted(cards.items(), key=lambda kv: order.get(kv[0], len(order)))
    ]


def free_agents(
    session: Session, league_id: UUID, *, position: str | None, limit: int
) -> list[FreeAgentRow]:
    """The best free agents the weekly run valued in this league, best first, leaving out anyone
    on a roster in the league's latest saved rosters (picked up since that run)."""
    lpv = LeaguePlayerValueRow
    injury = _latest_injury()
    rostered_now = (
        select(literal(1))
        .where(
            RosterEntryRow.league_id == league_id,
            RosterEntryRow.player_id == lpv.player_id,
            RosterEntryRow.as_of == _latest_roster_day(league_id),
        )
        .exists()
    )
    stmt = (
        select(
            PlayerRow.id,
            PlayerRow.full_name,
            PlayerRow.nba_team,
            PlayerRow.positions,
            lpv.slot.label("lpv_slot"),
            lpv.games_left,
            lpv.startable_left,
            lpv.per_game,
            lpv.value_over_replacement,
            lpv.as_of.label("lpv_as_of"),
            injury,
        )
        .select_from(lpv)
        .join(PlayerRow, PlayerRow.id == lpv.player_id)
        .outerjoin(injury, true())
        .where(lpv.league_id == league_id, lpv.team_external_id.is_(None), ~rostered_now)
        .order_by((lpv.per_game * lpv.games_left).desc(), lpv.per_game.desc(), PlayerRow.full_name)
        .limit(limit)
    )
    if position is not None:
        stmt = stmt.where(PlayerRow.positions.contains([position]))
    out: list[FreeAgentRow] = []
    for row in session.execute(stmt):
        value = _value(row)
        if value is not None:  # always: the select starts from league_player_values
            out.append(FreeAgentRow(_name(row), value, _injury(row)))
    return out


def latest_weekly_sheet(
    session: Session, league_id: UUID
) -> tuple[datetime, dict[str, Any]] | None:
    """The newest saved weekly sheet's JSON and time, by the (league, as_of) index."""
    row = session.execute(
        select(FactSheetRow.as_of, FactSheetRow.sheet)
        .where(FactSheetRow.league_id == league_id, FactSheetRow.kind == SheetKind.WEEKLY.value)
        .order_by(FactSheetRow.as_of.desc())
        .limit(1)
    ).first()
    return None if row is None else (row.as_of, row.sheet)


def call_history(
    session: Session, league_id: UUID, *, call_type: str | None, limit: int
) -> list[CallRow]:
    """The league's newest calls first, by the (league, created_at) index. Shadow calls are never
    shown to the user, so they're left out."""
    rec = RecommendationRow
    stmt = (
        select(
            rec.id,
            rec.created_at,
            rec.call_type,
            rec.claim,
            rec.expected_value,
            rec.confidence,
            rec.producer["agent_setup"].astext.label("agent_setup"),
            rec.first_tip_utc,
        )
        .where(rec.league_id == league_id, rec.is_shadow.is_(False))
        .order_by(rec.created_at.desc())
        .limit(limit)
    )
    if call_type is not None:
        stmt = stmt.where(rec.call_type == call_type)
    return [
        CallRow(
            r.id,
            r.created_at,
            r.call_type,
            r.claim,
            r.expected_value,
            r.confidence,
            r.agent_setup or "",
            r.first_tip_utc,
        )
        for r in session.execute(stmt)
    ]
