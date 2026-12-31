"""What the API sends and accepts. The reports are the domain's own `ReportDocument`, so the
phone renders exactly what the jobs saved."""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fantasy_helper.domain._base import UtcDatetime
from fantasy_helper.domain.chat import Agreement, ChatMessage, SaidPart, TurnStatus
from fantasy_helper.domain.drafts import Confidence
from fantasy_helper.domain.facts import FactMatchup
from fantasy_helper.domain.league import LeagueFormat
from fantasy_helper.domain.push import is_push_service
from fantasy_helper.domain.reports import GameDay, ReportDocument
from fantasy_helper.domain.screens import PointRange, Swing
from fantasy_helper.domain.takes import Conviction, Direction, Horizon, TakeText
from fantasy_helper.domain.totals import RunningTotals


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Health(Strict):
    status: Literal["ok"]
    version: str


class LeagueOut(Strict):
    id: UUID
    name: str
    platform: str
    format: LeagueFormat | None = None  # None until the first ingest has read its rules


class Me(Strict):
    name: str
    timezone: str
    leagues: list[LeagueOut]
    chat: bool  # whether this user can talk with Carter (ADR 0072)


class ReportsOut(Strict):
    for_date: date | None  # None when nothing is saved yet
    reports: list[ReportDocument]
    # Daily reports only: the NBA games on `for_date` (the same for every league, so the app
    # shows it once). None for weekly reports and when nothing is saved.
    games: GameDay | None = None
    # The players these reports name -> ESPN's number for each, which is what a photo's
    # address is made from. A player ESPN doesn't know is left out (the app shows initials).
    espn_ids: dict[UUID, str] = Field(default_factory=dict)


class PushKey(Strict):
    public_key: str


class PushKeys(Strict):
    p256dh: str = Field(min_length=1, max_length=256)
    auth: str = Field(min_length=1, max_length=256)


class SubscriptionIn(Strict):
    """The shape a browser's `PushSubscription.toJSON()` gives."""

    endpoint: str = Field(min_length=12, max_length=2048, pattern=r"^https://")
    keys: PushKeys

    # Only an address on a known push service is saved (a 422 otherwise, before anything is
    # written): the report jobs send to it, so any other address would have them send a request
    # wherever a signed-in user pointed it (ADR 0030; the list is domain/push.py's).
    @field_validator("endpoint")
    @classmethod
    def _on_a_known_push_service(cls, endpoint: str) -> str:
        if not is_push_service(endpoint):
            raise ValueError("not the address of a known push service")
        return endpoint


class SubscriptionOut(Strict):
    endpoint: str


class SubscriptionRemove(Strict):
    endpoint: str = Field(min_length=12, max_length=2048)


class LockIn(Strict):
    """One player's game in one league. What the app sends to say it was locked, or to undo that."""

    league_id: UUID
    player_id: UUID
    game_id: UUID


class LockOut(Strict):
    league_id: UUID
    player_id: UUID
    game_id: UUID
    locked_at: UtcDatetime


class LocksOut(Strict):
    """The user's recent locks, so a card can show that it was answered."""

    locks: list[LockOut]


class MissedGame(Strict):
    """A game the user says a player won't play."""

    player_id: UUID
    day: date


class RecalculateIn(Strict):
    """The locks aren't sent: the server reads the ones it has saved."""

    report_id: UUID
    missed: list[MissedGame] = Field(default_factory=list, max_length=100)


class GameAhead(Strict):
    day: date
    points: float  # what he is expected to score if he plays
    chance: float = Field(ge=0, le=1)  # of playing, as the app has it; a missed game keeps its own


class PlayerAhead(Strict):
    player_id: UUID
    name: str
    espn_id: str | None  # for his photo
    games: list[GameAhead]


class RecalculateOut(Strict):
    """The same week worked out twice from the morning's projections: as it was saved, and with
    the locks and missed games. Never logged or graded (ADR 0064)."""

    before: FactMatchup
    after: FactMatchup
    totals: RunningTotals | None  # `after`'s graph, where the league has one
    my_range: PointRange | None = None  # `after`'s likely finals, and who may still not play
    their_range: PointRange | None = None
    swings: tuple[Swing, ...] = ()
    # Everyone with a game left whose week isn't settled by a lock.
    mine: list[PlayerAhead]
    theirs: list[PlayerAhead]


class TakeIn(Strict):
    """An opinion about a player (ADR 0013). `supersedes_id` names the earlier take it replaces."""

    player_id: UUID
    direction: Direction | None  # against what the app expects of him. null: words only
    horizon_days: Horizon | None  # null: for the rest of the season. Never left out.
    conviction: Conviction | None
    text: TakeText
    supersedes_id: UUID | None = None


class TakeOut(Strict):
    id: UUID
    player_id: UUID
    player_name: str
    espn_id: str | None  # for his photo
    direction: Direction | None
    horizon_days: Horizon | None  # null: for the rest of the season
    conviction: int | None
    text: str
    created_at: UtcDatetime
    # When the take is up and can be graded. Null if the season's schedule isn't loaded.
    window_end: UtcDatetime | None
    supersedes_id: UUID | None
    superseded_by_id: UUID | None  # None while this is what the user thinks now


class TakesOut(Strict):
    """All the user's takes, newest first, the replaced ones included."""

    takes: list[TakeOut]


class PlayerOut(Strict):
    id: UUID
    name: str
    team: str | None  # none: a free agent in the NBA
    positions: list[str]
    espn_id: str | None  # for his photo


class PerGameOut(Strict):
    minutes: float
    points: float
    rebounds: float
    assists: float
    steals: float
    blocks: float
    threes: float


class FantasyPointsOut(Strict):
    """Per game, in one league's scoring."""

    so_far: float | None
    expected: float | None


class PlayerNumbersOut(Strict):
    """What a take about him argues with."""

    games: int  # played this season
    so_far: PerGameOut | None  # his average. Null before his first game
    expected: PerGameOut | None  # what the app expects from here on. Null with nothing to go on
    # What `expected` adds to his own games: ESPN's projection, or for a player it doesn't
    # project, the average of its lowest ones.
    projection: Literal["espn", "stand_in"] | None
    # In the league asked about. Null without one, or in a categories league.
    fantasy_points: FantasyPointsOut | None


class PlayersOut(Strict):
    """The players a search found, best match first."""

    players: list[PlayerOut]


class ChatIn(Strict):
    league_id: UUID
    message: ChatMessage


class ChatPersonOut(Strict):
    id: UUID
    name: str
    espn_id: str | None  # for his photo


class ChatCallOut(Strict):
    """A choice Carter made: what to do, and with whom."""

    does: Literal["add", "drop", "start", "trade", "stay"]
    words: str  # the same in words, such as "Add Joey Embleton, drop Ayo Dosanto"
    player: ChatPersonOut | None  # None: stand pat
    drop: ChatPersonOut | None


class ChatFirstOut(Strict):
    """Carter's own call, made and saved before it read the message or the user's takes."""

    call: ChatCallOut | None  # None: there was nothing to choose
    confidence: Confidence
    view: SaidPart
    reasons: tuple[SaidPart, ...]
    against: SaidPart


class ChatTakeOut(Strict):
    """Something the user said that sounds like a take. Not saved: that is the user's to do."""

    player: ChatPersonOut
    text: str


class ChatReplyOut(Strict):
    case_for: SaidPart | None
    case_against: SaidPart | None
    answer: SaidPart
    call: ChatCallOut | None
    confidence: Confidence
    changed_because: SaidPart | None  # only when it changed its mind
    agrees: Agreement
    take: ChatTakeOut | None


class ChatTurnOut(Strict):
    """One message to Carter and what has come of it so far."""

    id: UUID
    created_at: UtcDatetime
    message: str
    status: TurnStatus
    first: ChatFirstOut | None
    reply: ChatReplyOut | None
    note: str | None  # a question back, or why there is no answer
    facts: tuple[str, ...]  # what was looked up, when no answer held up against it
    missing: tuple[str, ...]  # what this turn couldn't look up, and why


class ChatOut(Strict):
    """The latest subjects in one league, oldest first, and what the chat has cost in every
    league, in US dollars."""

    turns: list[ChatTurnOut]
    today_usd: float
    day_limit_usd: float
    month_usd: float
    month_limit_usd: float
