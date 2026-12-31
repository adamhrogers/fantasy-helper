"""Platform records: league data keyed by each platform's own IDs, before identity resolution.

Adapters produce these from raw responses. Ingest then maps each `PlayerKey` to a canonical
player through the identity crosswalk. Adapters never import the identity layer, so mapping a
response stays a pure function of the response (docs/architecture.md §3).
"""

from datetime import date
from enum import StrEnum

from pydantic import Field

from fantasy_helper.domain._base import DomainModel, UtcDatetime
from fantasy_helper.domain.league import LeagueRules
from fantasy_helper.domain.player import IdSource, Position
from fantasy_helper.domain.projections import InjuryStatus
from fantasy_helper.domain.stats import StatLine


class RulesRecord(DomainModel):
    rules: LeagueRules
    # Scoring settings with a non-zero value that no Stat maps to. Ingest alerts on these
    # rather than silently scoring the league wrong.
    unmapped_scoring: tuple[str, ...] = ()


class PlayerKey(DomainModel):
    source: IdSource
    external_id: str = Field(min_length=1)


class TeamRecord(DomainModel):
    external_id: str
    name: str  # a leaguemate's team name: private league data, never in fixtures or logs


class StandingsRecord(DomainModel):
    """One Sleeper team's season points once `week` was scored. A week's final is the difference
    between two of these (ADR 0069)."""

    team_external_id: str
    week: int = Field(ge=1)
    points_for: float
    points_against: float


class RosterEntryRecord(DomainModel):
    team_external_id: str
    player: PlayerKey
    slot: str  # a canonical slot name (domain.league.SLOT_POSITIONS)
    acquired_at: UtcDatetime | None = None
    acquisition_type: str | None = None  # "ADD", "DRAFT", "TRADE", … as the platform says


class MatchupSide(DomainModel):
    team_external_id: str
    total_points: float | None = None
    points_by_period: dict[int, float] = Field(default_factory=dict)  # ESPN: per scoring day
    player_points: dict[str, float] = Field(default_factory=dict)  # Sleeper: per player, the week
    # (in a lock-in league, any one of his games that week: never his counted one, ADR 0069)
    # ESPN: the matchup's running total in each category (by name: "PTS", "FG%"), as ESPN counts
    # it. A check on our own totals, never an input (ADR 0022).
    category_scores: dict[str, float] = Field(default_factory=dict)


class MatchupRecord(DomainModel):
    external_id: str
    period: int  # ESPN matchup period or Sleeper week
    home: MatchupSide
    away: MatchupSide | None = None  # None for a bye
    winner: str | None = None  # "home", "away", "tie", or None while undecided


class TransactionKind(StrEnum):
    FREE_AGENT = "free_agent"
    WAIVER = "waiver"
    TRADE = "trade"
    COMMISSIONER = "commissioner"
    OTHER = "other"


class TransactionStatus(StrEnum):
    EXECUTED = "executed"
    PROPOSED = "proposed"
    PENDING = "pending"
    DECLINED = "declined"
    VETOED = "vetoed"
    CANCELED = "canceled"
    FAILED = "failed"


class ItemAction(StrEnum):
    ADD = "add"
    DROP = "drop"
    TRADE = "trade"


class TransactionItem(DomainModel):
    player: PlayerKey
    action: ItemAction
    from_team: str | None = None  # None means free agency or waivers
    to_team: str | None = None


class TransactionRecord(DomainModel):
    external_id: str
    kind: TransactionKind
    status: TransactionStatus
    team_external_id: str | None = None  # who initiated it
    proposed_at: UtcDatetime | None = None
    scoring_period: int | None = None  # ESPN scoring day or Sleeper week
    items: tuple[TransactionItem, ...] = ()

    @property
    def is_completed_trade(self) -> bool:
        return self.kind is TransactionKind.TRADE and self.status is TransactionStatus.EXECUTED


class SourcePlayer(DomainModel):
    """A player as one platform describes them. Identity links these across platforms."""

    key: PlayerKey
    full_name: str = Field(min_length=1)
    nba_team: str | None = None  # a code from domain.player.NBA_TEAMS; None for free agents
    positions: tuple[Position, ...] = ()
    active: bool = True
    birth_date: date | None = None  # never changes in a trade: the strongest matching key


class InjuryRecord(DomainModel):
    player: PlayerKey
    status: InjuryStatus
    note: str | None = None


class GameStatusRecord(DomainModel):
    """What the NBA's injury report says about one player for one game. The report has no player ID,
    so he's known by name and team."""

    name: str = Field(min_length=1)
    nba_team: str
    game_date: date
    status: InjuryStatus


class NewsRecord(DomainModel):
    """One note about one player, in the provider's own words: text to quote, never to trust."""

    player: PlayerKey
    external_id: str
    headline: str
    body: str | None = None
    published_at: UtcDatetime
    modified_at: UtcDatetime


class ProjectionRecord(DomainModel):
    player: PlayerKey
    per_game: StatLine
    games: float | None = None  # projected games, when the provider gives them
    game_date: date | None = None  # set when the projection is for one game


class GameLogRecord(DomainModel):
    """One player's line in one NBA game, as the platform reports it (a box score row)."""

    player: PlayerKey
    external_game_id: str = Field(min_length=1)  # ESPN's game ID, as in ScheduledGameRecord
    season: int  # the season's end year: 2027 for 2026-27
    scoring_period: int  # ESPN's scoring day (1 = opening night)
    team: str | None = None  # the player's NBA team in that game (trades move players)
    played: bool  # False for a game he sat out: still a row, with no stats
    stats: StatLine


class ScheduledGameRecord(DomainModel):
    external_id: str  # ESPN's game ID
    scoring_period: int  # ESPN's scoring day (1 = opening night)
    tip_utc: UtcDatetime
    home_team: str
    away_team: str
