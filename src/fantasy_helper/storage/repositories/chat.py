"""The chat's turns (ADR 0071). A turn is opened with its message, filled in as it is answered,
and closed once; a trigger refuses anything else. Every read takes the user."""

from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from fantasy_helper.domain.chat import ChatQuestion, ChatReply, ChatTurn, OwnCall, TurnStatus
from fantasy_helper.storage.tables import ChatTurnRow

_QUESTION = TypeAdapter(ChatQuestion)


class BusyError(Exception):
    """Another message of this user's is still being answered."""


class TurnClosedError(RuntimeError):
    """The turn is over, so nothing more can be written to it."""


def find(session: Session, user_id: UUID, turn_id: UUID) -> ChatTurn | None:
    row = session.scalar(
        select(ChatTurnRow).where(ChatTurnRow.user_id == user_id, ChatTurnRow.id == turn_id)
    )
    return None if row is None else _to_domain(row)


def open_turn(session: Session, turn: ChatTurn) -> None:
    """Save the message before anything is asked. Raises `BusyError` while another is open. The
    id is checked by the caller (`find`), so a clash here is always the open one."""
    added = session.scalar(
        pg_insert(ChatTurnRow)
        .values(
            id=turn.id, topic_id=turn.id, user_id=turn.user_id, league_id=turn.league_id,
            created_at=turn.created_at, message=turn.message, status=TurnStatus.OPEN.value,
        )
        .on_conflict_do_nothing()
        .returning(ChatTurnRow.id)
    )  # fmt: skip
    if added is None:
        raise BusyError


def close_abandoned(session: Session, user_id: UUID, *, before: datetime, now: datetime) -> None:
    """Fail a turn whose process died, so it doesn't block the next message for good."""
    session.execute(
        update(ChatTurnRow)
        .where(
            ChatTurnRow.user_id == user_id,
            ChatTurnRow.status == TurnStatus.OPEN.value,
            ChatTurnRow.created_at < before,
        )
        .values(status=TurnStatus.FAILED.value, note="It was cut off.", answered_at=now)
    )


def save(session: Session, turn: ChatTurn) -> None:
    """Everything known about an open turn so far. Closes it when its status says so."""
    done = session.scalar(
        update(ChatTurnRow)
        .where(
            ChatTurnRow.id == turn.id,
            ChatTurnRow.user_id == turn.user_id,
            ChatTurnRow.status == TurnStatus.OPEN.value,
        )
        .values(
            topic_id=turn.topic_id,
            status=turn.status.value,
            question=None
            if turn.question is None
            else _QUESTION.dump_python(turn.question, mode="json"),
            own_call=None if turn.own_call is None else turn.own_call.model_dump(mode="json"),
            reply=None if turn.reply is None else turn.reply.model_dump(mode="json"),
            note=turn.note,
            answered_at=turn.answered_at,
        )
        .returning(ChatTurnRow.id)
    )
    if done is None:
        raise TurnClosedError


def latest_topic(
    session: Session, user_id: UUID, league_id: UUID, *, since: datetime
) -> list[ChatTurn]:
    """The turns of the subject last discussed in this league, oldest first. Empty when that
    subject was raised before `since`, or nothing came of it."""
    mine = (ChatTurnRow.user_id == user_id, ChatTurnRow.league_id == league_id)
    topic = session.scalar(
        select(ChatTurnRow.id)
        .where(
            *mine, ChatTurnRow.id == ChatTurnRow.topic_id, ChatTurnRow.question.is_not(None),
            ChatTurnRow.status != TurnStatus.OPEN.value,
        )
        .order_by(ChatTurnRow.created_at.desc())
        .limit(1)
    )  # fmt: skip
    if topic is None:
        return []
    rows = session.scalars(
        select(ChatTurnRow)
        .where(*mine, ChatTurnRow.topic_id == topic, ChatTurnRow.status != TurnStatus.OPEN.value)
        .order_by(ChatTurnRow.created_at)
    )
    turns = [_to_domain(row) for row in rows]
    return turns if turns[0].created_at >= since else []


def recent(session: Session, user_id: UUID, league_id: UUID, *, limit: int) -> list[ChatTurn]:
    """The subjects of the last `limit` messages in this league, whole, oldest first."""
    mine = (ChatTurnRow.user_id == user_id, ChatTurnRow.league_id == league_id)
    last = (
        select(ChatTurnRow.topic_id)
        .where(*mine)
        .order_by(ChatTurnRow.created_at.desc())
        .limit(limit)
        .subquery()
    )
    rows = session.scalars(
        select(ChatTurnRow)
        .where(*mine, ChatTurnRow.topic_id.in_(select(last.c.topic_id)))
        .order_by(ChatTurnRow.created_at, ChatTurnRow.id)
    )
    return [_to_domain(row) for row in rows]


def latest_question(session: Session, user_id: UUID, topic_id: UUID) -> ChatQuestion | None:
    """The question of a subject as it stands, with every player brought in since."""
    row = session.scalar(
        select(ChatTurnRow.question)
        .where(
            ChatTurnRow.user_id == user_id, ChatTurnRow.topic_id == topic_id,
            ChatTurnRow.question.is_not(None),
        )
        .order_by(ChatTurnRow.created_at.desc())
        .limit(1)
    )  # fmt: skip
    return None if row is None else _QUESTION.validate_python(row)


def _to_domain(row: ChatTurnRow) -> ChatTurn:
    return ChatTurn(
        id=row.id,
        topic_id=row.topic_id,
        user_id=row.user_id,
        league_id=row.league_id,
        created_at=row.created_at,
        message=row.message,
        status=TurnStatus(row.status),
        question=None if row.question is None else _QUESTION.validate_python(row.question),
        own_call=None if row.own_call is None else OwnCall.model_validate(row.own_call),
        reply=None if row.reply is None else ChatReply.model_validate(row.reply),
        note=row.note,
        answered_at=row.answered_at,
    )
