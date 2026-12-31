"""Per-league data: settings versions, teams, daily rosters, matchups and transactions."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from sqlalchemy import delete, func, insert, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import LeagueFormat, LeagueRules
from fantasy_helper.domain.records import (
    MatchupRecord,
    RosterEntryRecord,
    RulesRecord,
    StandingsRecord,
    TeamRecord,
    TransactionRecord,
)
from fantasy_helper.storage.tables import (
    LeagueSettingsVersionRow,
    MatchupRow,
    RosterEntryRow,
    StandingsRow,
    TeamRow,
    TransactionRow,
)


def save_rules(
    session: Session, league_id: UUID, record: RulesRecord, at: datetime
) -> tuple[int, bool]:
    """Store a new settings version only when the rules changed. Returns (version, created)."""
    latest = session.execute(
        select(LeagueSettingsVersionRow.version, LeagueSettingsVersionRow.content_hash)
        .where(LeagueSettingsVersionRow.league_id == league_id)
        .order_by(LeagueSettingsVersionRow.version.desc())
        .limit(1)
    ).first()
    content_hash = record.rules.content_hash
    if latest is not None and latest.content_hash == content_hash:
        return latest.version, False
    version = (latest.version if latest else 0) + 1
    session.add(
        LeagueSettingsVersionRow(
            id=uuid.uuid4(),
            league_id=league_id,
            version=version,
            content_hash=content_hash,
            rules=record.rules.model_dump(mode="json"),
            unmapped_scoring=list(record.unmapped_scoring),
            effective_from=at,
        )
    )
    session.flush()
    return version, True


def upsert_teams(session: Session, league_id: UUID, teams: list[TeamRecord]) -> int:
    if not teams:
        return 0
    stmt = pg_insert(TeamRow).values(
        [{"id": uuid.uuid4(), "league_id": league_id, "external_id": t.external_id, "name": t.name}
         for t in teams]
    )  # fmt: skip
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["league_id", "external_id"],
            set_={"name": stmt.excluded.name, "updated_at": func.now()},
        )
    )
    return len(teams)


def replace_roster(
    session: Session, league_id: UUID, as_of: date, entries: list[tuple[RosterEntryRecord, UUID]]
) -> int:
    """Today's roster snapshot for a league: re-running the same day replaces it."""
    session.execute(
        delete(RosterEntryRow).where(
            RosterEntryRow.league_id == league_id, RosterEntryRow.as_of == as_of
        )
    )
    if entries:
        session.execute(
            insert(RosterEntryRow),
            [
                {
                    "id": uuid.uuid4(), "league_id": league_id, "as_of": as_of,
                    "team_external_id": e.team_external_id, "player_id": player_id, "slot": e.slot,
                    "acquired_at": e.acquired_at, "acquisition_type": e.acquisition_type,
                }
                for e, player_id in entries
            ],
        )  # fmt: skip
    return len(entries)


def upsert_matchups(session: Session, league_id: UUID, matchups: list[MatchupRecord]) -> int:
    if not matchups:
        return 0
    rows = [
        {
            "id": uuid.uuid4(),
            "league_id": league_id,
            "external_id": m.external_id,
            "period": m.period,
            "home_team": m.home.team_external_id,
            "away_team": m.away.team_external_id if m.away else None,
            "home_points": m.home.total_points,
            "away_points": m.away.total_points if m.away else None,
            "winner": m.winner,
            "detail": {
                side: {
                    "points_by_period": {str(k): v for k, v in s.points_by_period.items()},
                    "player_points": s.player_points,
                    "category_scores": s.category_scores,
                }
                for side, s in (("home", m.home), ("away", m.away))
                if s is not None
            },
        }
        for m in matchups
    ]
    stmt = pg_insert(MatchupRow).values(rows)
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["league_id", "external_id"],
            set_={
                col: stmt.excluded[col]
                for col in (
                    "period",
                    "home_team",
                    "away_team",
                    "home_points",
                    "away_points",
                    "winner",
                    "detail",
                )
            }
            | {"updated_at": func.now()},
        )
    )
    return len(rows)


def upsert_transactions(session: Session, league_id: UUID, records: list[TransactionRecord]) -> int:
    """Statuses change over time (a pending trade executes), so existing rows are updated."""
    if not records:
        return 0
    rows = {
        r.external_id: {
            "id": uuid.uuid4(),
            "league_id": league_id,
            "external_id": r.external_id,
            "kind": r.kind.value,
            "status": r.status.value,
            "team_external_id": r.team_external_id,
            "proposed_at": r.proposed_at,
            "scoring_period": r.scoring_period,
            "items": [
                {
                    "source": i.player.source.value,
                    "external_id": i.player.external_id,
                    "action": i.action.value,
                    "from_team": i.from_team,
                    "to_team": i.to_team,
                }
                for i in r.items
            ],
        }
        for r in records
    }
    stmt = pg_insert(TransactionRow).values(list(rows.values()))
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["league_id", "external_id"],
            set_={
                col: stmt.excluded[col]
                for col in (
                    "kind",
                    "status",
                    "team_external_id",
                    "proposed_at",
                    "scoring_period",
                    "items",
                )
            }
            | {"updated_at": func.now()},
        )
    )
    return len(rows)


# ------------------------------------------------------------------------------- reading


def _rules(row: LeagueSettingsVersionRow) -> LeagueRules:
    # The stored JSON includes the computed content_hash, which isn't an input field.
    return LeagueRules.model_validate({k: v for k, v in row.rules.items() if k != "content_hash"})


def latest_rules(session: Session, league_id: UUID) -> tuple[int, LeagueRules] | None:
    """The league's current settings version and rules."""
    row = session.scalars(
        select(LeagueSettingsVersionRow)
        .where(LeagueSettingsVersionRow.league_id == league_id)
        .order_by(LeagueSettingsVersionRow.version.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    return row.version, _rules(row)


def latest_formats(session: Session, league_ids: Sequence[UUID]) -> dict[UUID, LeagueFormat]:
    """How each league is played (points, categories, lock-in), by its current rules: one query
    for all of them. A league whose rules were never loaded is left out."""
    version = LeagueSettingsVersionRow
    rows = session.scalars(
        select(version)
        .where(version.league_id.in_(league_ids))
        .ext(distinct_on(version.league_id))
        .order_by(version.league_id, version.version.desc())
    )
    return {row.league_id: _rules(row).format for row in rows}


def rules_at_version(session: Session, league_id: UUID, version: int) -> LeagueRules | None:
    """The league's rules at one exact settings version, or None if that version isn't saved.
    Never falls back to the latest: a call is graded by the rules it was made under."""
    row = session.scalars(
        select(LeagueSettingsVersionRow).where(
            LeagueSettingsVersionRow.league_id == league_id,
            LeagueSettingsVersionRow.version == version,
        )
    ).first()
    if row is None or not isinstance(row.rules, dict):
        return None  # saved rules that aren't a JSON object can't be read: no rules
    return _rules(row)


def matchups_in_periods(
    session: Session, league_id: UUID, periods: Sequence[int]
) -> list[MatchupRow]:
    """Every matchup of a league in the given periods, for one batch read."""
    return list(
        session.scalars(
            select(MatchupRow).where(
                MatchupRow.league_id == league_id, MatchupRow.period.in_(list(periods))
            )
        )
    )


def latest_roster(
    session: Session, league_id: UUID, team_external_id: str
) -> list[tuple[UUID, str]]:
    """(player ID, slot) for one team, from the league's most recent daily roster snapshot."""
    as_of = session.scalar(
        select(func.max(RosterEntryRow.as_of)).where(RosterEntryRow.league_id == league_id)
    )
    if as_of is None:
        return []
    rows = session.execute(
        select(RosterEntryRow.player_id, RosterEntryRow.slot).where(
            RosterEntryRow.league_id == league_id,
            RosterEntryRow.as_of == as_of,
            RosterEntryRow.team_external_id == team_external_id,
        )
    )
    return [(player_id, slot) for player_id, slot in rows]


def reported_player_points(
    session: Session, league_id: UUID, period: int, team_external_id: str
) -> dict[str, float] | None:
    """The points the platform reports for each of a team's players in one period (Sleeper:
    the week), keyed by the platform's player ID. Checks only, never scoring (ADR 0022)."""
    row = session.scalars(
        select(MatchupRow).where(
            MatchupRow.league_id == league_id,
            MatchupRow.period == period,
            (MatchupRow.home_team == team_external_id) | (MatchupRow.away_team == team_external_id),
        )
    ).first()
    if row is None:
        return None
    side = "home" if row.home_team == team_external_id else "away"
    points = (row.detail.get(side) or {}).get("player_points") or {}
    return {str(k): float(v) for k, v in points.items()}


def team_names(session: Session, league_id: UUID) -> dict[str, str]:
    rows = session.execute(
        select(TeamRow.external_id, TeamRow.name).where(TeamRow.league_id == league_id)
    )
    return {ext: name for ext, name in rows}


def pairings(session: Session, league_id: UUID, period: int) -> list[tuple[str, str]]:
    """The two teams of every matchup in a period. A team with a bye has none."""
    rows = session.execute(
        select(MatchupRow.home_team, MatchupRow.away_team)
        .where(MatchupRow.league_id == league_id, MatchupRow.period == period)
        .order_by(MatchupRow.external_id)
    )
    return [(home, away) for home, away in rows if away is not None]


def platform_finals(session: Session, league_id: UUID, before: int) -> dict[tuple[int, str], float]:
    """{(period, team): points} for the periods before one, as the platform's matchups show them.
    Not a Sleeper lock-in league's finals: its matchups show one of each player's games, and
    which one changes from one download to the next: see `weekly_finals` (ADR 0069)."""
    out: dict[tuple[int, str], float] = {}
    for row in session.scalars(
        select(MatchupRow).where(MatchupRow.league_id == league_id, MatchupRow.period < before)
    ):
        for team, points in ((row.home_team, row.home_points), (row.away_team, row.away_points)):
            if team is not None and points is not None:
                out[row.period, team] = float(points)
    return out


def opponent(session: Session, league_id: UUID, period: int, team_external_id: str) -> str | None:
    """The team I face in a matchup period (ESPN's matchup period, Sleeper's week)."""
    row = session.scalars(
        select(MatchupRow).where(
            MatchupRow.league_id == league_id,
            MatchupRow.period == period,
            (MatchupRow.home_team == team_external_id) | (MatchupRow.away_team == team_external_id),
        )
    ).first()
    if row is None:
        return None
    return row.away_team if row.home_team == team_external_id else row.home_team


def latest_rosters(session: Session, league_id: UUID) -> list[tuple[str, UUID, str]]:
    """(team, player ID, slot) for every team, from the league's latest daily snapshot."""
    as_of = session.scalar(
        select(func.max(RosterEntryRow.as_of)).where(RosterEntryRow.league_id == league_id)
    )
    if as_of is None:
        return []
    rows = session.execute(
        select(
            RosterEntryRow.team_external_id, RosterEntryRow.player_id, RosterEntryRow.slot
        ).where(RosterEntryRow.league_id == league_id, RosterEntryRow.as_of == as_of)
    )
    return [(team, pid, slot) for team, pid, slot in rows]


def adds_since(session: Session, league_id: UUID, team_external_id: str, since: datetime) -> int:
    """Completed pickups (free agent or waiver, with an add) by one team since a moment."""
    rows = session.scalars(
        select(TransactionRow).where(
            TransactionRow.league_id == league_id,
            TransactionRow.team_external_id == team_external_id,
            TransactionRow.kind.in_(["free_agent", "waiver"]),
            TransactionRow.status == "executed",
            TransactionRow.proposed_at >= since,
        )
    )
    return sum(1 for t in rows if any(i.get("action") == "add" for i in t.items))


def reported_points_by_period(
    session: Session, league_id: UUID, period: int
) -> list[tuple[str, float]]:
    """(platform player ID, reported points) for every player on both sides of every matchup in
    one period. Checks only, never scoring (ADR 0022)."""
    out: list[tuple[str, float]] = []
    for row in session.scalars(
        select(MatchupRow).where(MatchupRow.league_id == league_id, MatchupRow.period == period)
    ):
        for side in row.detail.values():
            for pid, points in ((side or {}).get("player_points") or {}).items():
                out.append((str(pid), float(points)))
    return out


def roster_on(session: Session, league_id: UUID, as_of: date) -> list[tuple[str, UUID, str]]:
    """(team, player ID, slot) for every team on one day, if that day's snapshot exists."""
    rows = session.execute(
        select(
            RosterEntryRow.team_external_id, RosterEntryRow.player_id, RosterEntryRow.slot
        ).where(RosterEntryRow.league_id == league_id, RosterEntryRow.as_of == as_of)
    )
    return [(team, pid, slot) for team, pid, slot in rows]


def reported_team_points(
    session: Session, league_id: UUID, period: int, team_external_id: str
) -> dict[int, float]:
    """A team's points per scoring day in one matchup, as the platform reports them (ESPN).
    Checks only, never scoring (ADR 0022)."""
    row = session.scalars(
        select(MatchupRow).where(
            MatchupRow.league_id == league_id,
            MatchupRow.period == period,
            (MatchupRow.home_team == team_external_id) | (MatchupRow.away_team == team_external_id),
        )
    ).first()
    if row is None:
        return {}
    side = "home" if row.home_team == team_external_id else "away"
    by_day = (row.detail.get(side) or {}).get("points_by_period") or {}
    return {int(k): float(v) for k, v in by_day.items()}


def _my_matchup(
    session: Session, league_id: UUID, period: int, team_external_id: str
) -> tuple[MatchupRow, str] | None:
    """The matchup a team plays in one period, and which side of it the team is."""
    row = session.scalars(
        select(MatchupRow).where(
            MatchupRow.league_id == league_id,
            MatchupRow.period == period,
            (MatchupRow.home_team == team_external_id) | (MatchupRow.away_team == team_external_id),
        )
    ).first()
    if row is None:
        return None
    return row, "home" if row.home_team == team_external_id else "away"


def reported_category_scores(
    session: Session, league_id: UUID, period: int, team_external_id: str
) -> dict[str, float]:
    """A team's running total in each category over one matchup period, as the platform counts
    it (ESPN), keyed by category name. Checks only, never scoring (ADR 0022)."""
    found = _my_matchup(session, league_id, period, team_external_id)
    if found is None:
        return {}
    row, side = found
    scores = (row.detail.get(side) or {}).get("category_scores") or {}
    return {str(k): float(v) for k, v in scores.items()}


def upsert_standings(session: Session, league_id: UUID, records: list[StandingsRecord]) -> int:
    """The last save for a week wins, so a stat correction before the next week is kept."""
    if not records:
        return 0
    stmt = pg_insert(StandingsRow).values(
        [{"league_id": league_id, **r.model_dump(mode="python")} for r in records]
    )
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["league_id", "team_external_id", "week"],
            set_={
                "points_for": stmt.excluded.points_for,
                "points_against": stmt.excluded.points_against,
                "updated_at": func.now(),
            },
        )
    )
    return len(records)


def weekly_finals(session: Session, league_id: UUID) -> dict[tuple[int, str], float]:
    """{(week, team): its final} for every finished week of a Sleeper league that can be worked
    out: a team's season points after the week, less those after the week before (ADR 0069). A week
    without both is left out, and so is one where no team gained anything (the standings may not
    count the playoffs). One team at 0 is a real final: an empty lineup."""
    by_week: dict[int, dict[str, float]] = {}
    for row in session.scalars(select(StandingsRow).where(StandingsRow.league_id == league_id)):
        by_week.setdefault(row.week, {})[row.team_external_id] = row.points_for
    finals: dict[tuple[int, str], float] = {}
    for week, after in by_week.items():
        before = dict.fromkeys(after, 0.0) if week == 1 else by_week.get(week - 1, {})
        if before.keys() != after.keys():
            continue
        gained = {team: round(after[team] - before[team], 2) for team in after}
        if any(points > 0 for points in gained.values()):
            finals |= {(week, team): points for team, points in gained.items()}
    return finals


@dataclass(frozen=True)
class Add:
    """One player added by one team through free agency or waivers, with the platform's own
    player ID (identity resolves it when read)."""

    source: str  # "espn" or "sleeper"
    external_id: str
    team_external_id: str
    proposed_at: datetime
    kind: str  # "free_agent" or "waiver"


def recent_adds(
    session: Session, league_id: UUID, since: datetime, until: datetime | None = None
) -> list[Add]:
    """Completed free-agent and waiver adds by any team from `since` (inclusive) up to `until`
    (exclusive, when given), oldest first."""
    query = select(TransactionRow).where(
        TransactionRow.league_id == league_id,
        TransactionRow.kind.in_(["free_agent", "waiver"]),
        TransactionRow.status == "executed",
        TransactionRow.proposed_at >= since,
    )
    if until is not None:
        query = query.where(TransactionRow.proposed_at < until)
    rows = session.scalars(query.order_by(TransactionRow.proposed_at))
    out = []
    for t in rows:
        for item in t.items:
            team = item.get("to_team") or t.team_external_id
            if item.get("action") == "add" and team is not None and t.proposed_at is not None:
                out.append(
                    Add(item["source"], str(item["external_id"]), str(team), t.proposed_at, t.kind)
                )
    return out


@dataclass(frozen=True)
class Pickup:
    """One completed free agent or waiver move that added someone, with the platform's own player
    IDs. A waiver's time is when it was claimed, not when it went through."""

    source: str
    proposed_at: datetime | None
    waiver: bool
    added: tuple[str, ...]
    dropped: tuple[str, ...]


def pickups(session: Session, league_id: UUID, team_external_id: str) -> list[Pickup]:
    """One team's pickups this season, oldest first, those with no saved time at the end."""
    rows = session.scalars(
        select(TransactionRow)
        .where(
            TransactionRow.league_id == league_id,
            TransactionRow.team_external_id == team_external_id,
            TransactionRow.kind.in_(["free_agent", "waiver"]),
            TransactionRow.status == "executed",
        )
        .order_by(TransactionRow.proposed_at.asc().nulls_last(), TransactionRow.external_id)
    )
    out = []
    for t in rows:
        by = {
            action: tuple(str(i["external_id"]) for i in t.items if i.get("action") == action)
            for action in ("add", "drop")
        }
        if by["add"]:
            source = next(i["source"] for i in t.items if i.get("action") == "add")
            out.append(Pickup(source, t.proposed_at, t.kind == "waiver", by["add"], by["drop"]))
    return out


def days_on_team(
    session: Session, league_id: UUID, team_external_id: str
) -> dict[UUID, list[date]]:
    """The days each player was on a team in the saved daily rosters, in order."""
    days: dict[UUID, list[date]] = {}
    for pid, as_of in session.execute(
        select(RosterEntryRow.player_id, RosterEntryRow.as_of)
        .where(
            RosterEntryRow.league_id == league_id,
            RosterEntryRow.team_external_id == team_external_id,
        )
        .order_by(RosterEntryRow.as_of)
    ):
        days.setdefault(pid, []).append(as_of)
    return days


@dataclass(frozen=True)
class RosterMove:
    """A player joining or leaving a team, at the moment it took effect, with the platform's own
    player ID (identity resolves it when read)."""

    source: str
    external_id: str
    team_external_id: str
    joined: bool  # True: added to the team; False: dropped by it
    at: datetime


# Moves that take effect the moment they're made. Checked against Sleeper's recorded responses
# (2026-11-06): a free-agent or commissioner move's `created` equals its `status_updated`. A waiver
# claim is processed later (overnight, 03:08 Eastern in the recording), and a trade goes through
# when it's accepted, so their stored time isn't when the player moved.
IMMEDIATE_KINDS = ("free_agent", "commissioner")


def immediate_moves(
    session: Session, league_id: UUID, since: datetime, until: datetime
) -> list[RosterMove]:
    """Executed free-agent and commissioner adds and drops from `since` (inclusive) up to `until`
    (exclusive), oldest first."""
    rows = session.scalars(
        select(TransactionRow)
        .where(
            TransactionRow.league_id == league_id,
            TransactionRow.kind.in_(IMMEDIATE_KINDS),
            TransactionRow.status == "executed",
            TransactionRow.proposed_at >= since,
            TransactionRow.proposed_at < until,
        )
        .order_by(TransactionRow.proposed_at)
    )
    out = []
    for t in rows:
        for item in t.items:
            action = item.get("action")
            if action not in ("add", "drop") or t.proposed_at is None:
                continue
            team = item.get("to_team" if action == "add" else "from_team") or t.team_external_id
            if team is not None:
                out.append(
                    RosterMove(
                        item["source"],
                        str(item["external_id"]),
                        str(team),
                        action == "add",
                        t.proposed_at,
                    )
                )
    return out
