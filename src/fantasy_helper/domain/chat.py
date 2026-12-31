"""The chat with Carter (ADR 0071): what a message asks, the question Carter gets, and its answers.

`pipeline` gathers the facts and saves each step, `brain` asks and checks, `storage` keeps the
turns and `mcp_server` answers the lookups. They can't all import each other, so the shapes live
here.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID

from pydantic import AfterValidator, Field, StringConstraints

from fantasy_helper.domain._base import DomainModel, UtcDatetime, one_line
from fantasy_helper.domain.drafts import Confidence
from fantasy_helper.domain.picks import PickReason

MESSAGE_MAX = 2000  # characters
ChatMessage = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MESSAGE_MAX),
    AfterValidator(one_line),
]

ABANDONED = timedelta(minutes=6)
"""An open turn older than this was cut off: no turn can take this long."""

Lookup = Callable[[str, Mapping[str, Any]], dict[str, Any]]
"""One of the read-only tools by name, with its arguments (ADRs 0049 and 0068). Raises
`LookupRefusedError` with the tool's own reason, such as a season too young to judge."""


class LookupRefusedError(Exception):
    """The tool said no. The message is ours and safe to show."""


class NotYoursError(ValueError):
    """The league isn't this user's, or the turn's id is taken by another message."""


class ChatKind(StrEnum):
    """What a message asks about. It decides which facts are gathered and what there is to
    choose."""

    ADD = "add"  # is this player worth adding (for that one)?
    WHO_TO_ADD = "who_to_add"
    WHO_TO_DROP = "who_to_drop"
    START = "start"  # who to start or play between named players
    TRADE = "trade"
    PLAYER = "player"  # what to make of a player, with nothing to decide
    LEAGUE = "league"  # my team, my matchup, my week
    TALK = "talk"  # basketball or fantasy talk that needs none of the above
    OFF_TOPIC = "off_topic"

    @property
    def decides(self) -> bool:
        """Whether it asks for a choice between things to do."""
        return self in {
            ChatKind.ADD, ChatKind.WHO_TO_ADD, ChatKind.WHO_TO_DROP, ChatKind.START, ChatKind.TRADE,
        }  # fmt: skip

    @property
    def own_call_first(self) -> bool:
        """Whether Carter answers before it reads the message. Not where there's nothing the
        user's opinion could sway."""
        return self not in {ChatKind.LEAGUE, ChatKind.TALK, ChatKind.OFF_TOPIC}


class ChatReading(DomainModel):
    """What a message asks, with every opinion left behind: only a kind and names, never words of
    the user's that could carry one."""

    kind: ChatKind
    same_subject: bool = Field(description="it goes on about the subject already being discussed")
    players: tuple[str, ...] = Field(
        description="names of the players asked about, or who would be added, started or got"
    )
    giving_up: tuple[str, ...] = Field(
        description="names of the players who would be dropped or traded away, if any"
    )


@dataclass(frozen=True)
class ChatFact:
    id: str  # "F12"; "U1" for what the user said, "T1" for a take
    text: str


@dataclass(frozen=True)
class ChatPlayer:
    id: str  # "P3"
    player_id: UUID
    name: str
    expected: float | None = None  # a game from here on, in the league's scoring, where known


STAND_PAT = "stay"
"""The choice of doing nothing."""


@dataclass(frozen=True)
class ChatQuestion:
    """A neutral question and its facts. Code writes the words, so nothing in it can lean the way
    the user does."""

    kind: ChatKind
    text: str
    players: tuple[ChatPlayer, ...]
    choices: tuple[str, ...]  # player ids and `STAND_PAT`; empty with nothing to decide
    drops: tuple[str, ...]  # who may go for the one coming in; empty when that isn't asked
    facts: tuple[ChatFact, ...]
    missing: tuple[str, ...] = ()  # facts that couldn't be had, and why
    points: bool = True  # `expected` is fantasy points; otherwise a categories league's score

    def player(self, choice: str | None) -> ChatPlayer | None:
        return next((p for p in self.players if p.id == choice), None)


class OwnCallAnswer(DomainModel):
    """Carter's own call, made before it reads the user's message or takes."""

    choice: str | None = Field(description="one of the choices' ids, or null if there are none")
    drop: str | None = Field(description="the id of who to drop for him, or null")
    view: PickReason = Field(description="the call in one or two sentences")
    reasons: tuple[PickReason, ...]
    against: PickReason = Field(description="the best case against it")
    confidence: Confidence


class Agreement(StrEnum):
    YES = "yes"
    PARTLY = "partly"
    NO = "no"
    NOT_ASKED = "no_opinion_given"


class TakeIdea(DomainModel):
    """Something the user said that sounds like a take. Nothing is saved unless they tap."""

    player: str = Field(description="the player's id, such as P2")
    text: str = Field(description="the take in the user's own words, one sentence")


class ReplyAnswer(DomainModel):
    case_for: PickReason | None
    case_against: PickReason | None
    answer: PickReason = Field(
        description="Carter's own call now, and what it makes of the user's view"
    )
    choice: str | None = Field(description="its choice now, or null if there are none")
    drop: str | None
    confidence: Confidence
    changed_because: PickReason | None = Field(
        description="only if the choice isn't the one it last made: what changed its mind"
    )
    agrees: Agreement
    take: TakeIdea | None


class SaidPart(DomainModel):
    """One checked sentence or two, with the facts it rests on, word for word."""

    text: str
    facts: tuple[str, ...]


class OwnCall(DomainModel):
    """The first call, as it is kept. `view`, `reasons` and `against` passed the checks."""

    choice: str | None
    drop: str | None
    view: SaidPart
    reasons: tuple[SaidPart, ...]
    against: SaidPart
    confidence: Confidence


class ChatReply(DomainModel):
    case_for: SaidPart | None
    case_against: SaidPart | None
    answer: SaidPart
    choice: str | None
    drop: str | None
    confidence: Confidence
    changed_because: SaidPart | None  # only when the choice isn't the one it last made
    agrees: Agreement
    take: TakeIdea | None  # `player` is one of the question's

    @property
    def changed(self) -> bool:
        return self.changed_because is not None


class TurnStatus(StrEnum):
    OPEN = "open"  # being answered
    ANSWERED = "answered"
    ASKED_BACK = "asked_back"  # it needs to know who is meant, or can't talk about this
    FACTS_ONLY = "facts_only"  # no answer passed the checks: the facts are shown without one
    OVER_LIMIT = "over_limit"  # the day's or the month's money is used up
    FAILED = "failed"


class ChatTurn(DomainModel):
    """One message and what came of it. `topic_id` is the turn that raised the subject: its own id
    when this one did. A later turn holds a question only when it brought in another player, and
    a first call only when the turns before it didn't get to one."""

    id: UUID
    topic_id: UUID
    user_id: UUID
    league_id: UUID
    created_at: UtcDatetime
    message: str = Field(min_length=1, max_length=MESSAGE_MAX)
    status: TurnStatus = TurnStatus.OPEN
    question: ChatQuestion | None = None
    own_call: OwnCall | None = None
    reply: ChatReply | None = None
    note: str | None = None  # our own words: a question back, or why there is no answer
    answered_at: UtcDatetime | None = None


@dataclass(frozen=True)
class Verdict[T]:
    checked: T | None  # only when there's no problem
    problems: Mapping[str, int]  # by kind: counts, never text
    words: tuple[str, ...] = ()  # the same problems, said to Claude for its second try
