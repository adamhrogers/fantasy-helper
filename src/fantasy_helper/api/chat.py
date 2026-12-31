"""The chat with Carter as the app reads it (ADR 0072): names and photos in place of the ids Carter
answers with, so the app works nothing out."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from fantasy_helper.api import schemas
from fantasy_helper.domain.chat import (
    STAND_PAT,
    ChatKind,
    ChatPlayer,
    ChatQuestion,
    ChatReply,
    ChatTurn,
    OwnCall,
    TurnStatus,
)
from fantasy_helper.domain.player import IdSource
from fantasy_helper.storage.repositories import chat, players


class Answer(Protocol):
    """Asks Carter, and gives back the finished turn. Raises `NotYoursError` and `BusyError`."""

    def __call__(
        self, engine: Engine, *, message: str, turn_id: UUID, user_id: UUID, league_id: UUID
    ) -> ChatTurn: ...


@dataclass(frozen=True)
class ChatService:
    answer: Answer
    day_limit_usd: Decimal
    month_limit_usd: Decimal


_DOES = {
    ChatKind.ADD: "add",
    ChatKind.WHO_TO_ADD: "add",
    ChatKind.WHO_TO_DROP: "drop",
    ChatKind.START: "start",
    ChatKind.TRADE: "trade",
}
_STAY = {ChatKind.WHO_TO_DROP: "Drop nobody", ChatKind.TRADE: "Turn the trade down"}


def turn_out(session: Session, turn: ChatTurn) -> schemas.ChatTurnOut:
    question = turn.question or chat.latest_question(session, turn.user_id, turn.topic_id)
    return _out(turn, question, _photos(session, [question]))


def turns_out(session: Session, turns: Sequence[ChatTurn]) -> list[schemas.ChatTurnOut]:
    """`turns` holds whole subjects, oldest first, so each finds its question among them."""
    asked: dict[UUID, ChatQuestion] = {}  # by subject, as it stood at each turn
    paired: list[tuple[ChatTurn, ChatQuestion | None]] = []
    for turn in turns:
        if turn.question is not None:
            asked[turn.topic_id] = turn.question
        paired.append((turn, asked.get(turn.topic_id)))
    photos = _photos(session, list(asked.values()))
    return [_out(turn, question, photos) for turn, question in paired]


def _photos(session: Session, questions: Sequence[ChatQuestion | None]) -> dict[UUID, str]:
    ids = {p.player_id for q in questions if q is not None for p in q.players}
    return players.external_ids(session, sorted(ids), IdSource.ESPN) if ids else {}


def _out(
    turn: ChatTurn, question: ChatQuestion | None, photos: dict[UUID, str]
) -> schemas.ChatTurnOut:
    def person(player: ChatPlayer) -> schemas.ChatPersonOut:
        return schemas.ChatPersonOut(
            id=player.player_id, name=player.name, espn_id=photos.get(player.player_id)
        )

    def call(made: OwnCall | ChatReply) -> schemas.ChatCallOut | None:
        if question is None or made.choice is None:
            return None
        if made.choice == STAND_PAT:
            words = _STAY.get(question.kind, "Stand pat")
            return schemas.ChatCallOut(does="stay", words=words, player=None, drop=None)
        player, drop = question.player(made.choice), question.player(made.drop)
        does = _DOES.get(question.kind)
        if player is None or does is None:
            return None
        if does == "trade":
            words = "Make the trade"
        else:
            words = f"{does.capitalize()} {player.name}"
            if drop is not None:
                words += f", drop {drop.name}"
        return schemas.ChatCallOut.model_validate(
            {"does": does, "words": words, "player": person(player),
             "drop": None if drop is None else person(drop)}
        )  # fmt: skip

    first, reply = turn.own_call, turn.reply
    idea = None if reply is None or question is None else reply.take
    about = None if idea is None or question is None else question.player(idea.player)
    return schemas.ChatTurnOut(
        id=turn.id,
        created_at=turn.created_at,
        message=turn.message,
        status=turn.status,
        first=None
        if first is None
        else schemas.ChatFirstOut(
            call=call(first), confidence=first.confidence, view=first.view,
            reasons=first.reasons, against=first.against,
        ),
        reply=None
        if reply is None
        else schemas.ChatReplyOut(
            case_for=reply.case_for, case_against=reply.case_against, answer=reply.answer,
            call=call(reply), confidence=reply.confidence, changed_because=reply.changed_because,
            agrees=reply.agrees,
            take=None
            if idea is None or about is None
            else schemas.ChatTakeOut(player=person(about), text=idea.text),
        ),
        note=turn.note,
        facts=()
        if turn.status is not TurnStatus.FACTS_ONLY or question is None
        else tuple(fact.text for fact in question.facts),
        missing=() if turn.question is None else turn.question.missing,
    )  # fmt: skip
