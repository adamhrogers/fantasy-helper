"""A pretend Carter for the demo API: no Claude, no cost. It saves a turn the way the real one does,
a step at a time, so the app shows each stage. A message with "broken" in it finds no answer."""

import time
from uuid import UUID

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from fantasy_helper.domain._base import utc_now
from fantasy_helper.domain.chat import (
    STAND_PAT,
    Agreement,
    ChatFact,
    ChatKind,
    ChatPlayer,
    ChatQuestion,
    ChatReply,
    ChatTurn,
    NotYoursError,
    OwnCall,
    SaidPart,
    TakeIdea,
    TurnStatus,
)
from fantasy_helper.domain.drafts import Confidence
from fantasy_helper.storage.repositories import chat, leagues
from fantasy_helper.storage.tables import PlayerRow

STEP_SECONDS = 1.0
FACTS = (
    "Joey Embleton (C, DEN), a free agent, 41.3 fantasy points expected a game from here on.",
    "Ayo Dosanto (PG, DEN), on your team, 22.8 fantasy points expected a game from here on.",
    "News on Joey Embleton: Back in the lineup. He played 34 minutes in his first game back.",
)


def said(words: str, *facts: int) -> SaidPart:
    return SaidPart(text=words, facts=tuple(FACTS[i] for i in facts))


def answer(
    engine: Engine, *, message: str, turn_id: UUID, user_id: UUID, league_id: UUID
) -> ChatTurn:
    turn = ChatTurn(id=turn_id, topic_id=turn_id, user_id=user_id, league_id=league_id,
                    created_at=utc_now(), message=message)  # fmt: skip
    with Session(engine) as session, session.begin():
        if leagues.get_for_user(session, user_id, league_id) is None:
            raise NotYoursError
        if (saved := chat.find(session, user_id, turn_id)) is not None:
            return saved
        chat.open_turn(session, turn)
        ids = {
            name: session.scalars(select(PlayerRow.id).where(PlayerRow.full_name == name)).first()
            for name in ("Joey Embleton", "Ayo Dosanto")
        }
    question = ChatQuestion(
        kind=ChatKind.ADD, text="Compare adding Joey Embleton with standing pat.",
        players=tuple(ChatPlayer(f"P{n}", pid, name)
                      for n, (name, pid) in enumerate(ids.items(), start=1) if pid is not None),
        choices=("P1", STAND_PAT), drops=("P2",),
        facts=tuple(ChatFact(f"F{n}", text) for n, text in enumerate(FACTS, start=1)),
        missing=("this week's best free agents (the schedule isn't loaded)",),
    )  # fmt: skip

    def save(**changes: object) -> None:
        nonlocal turn
        time.sleep(STEP_SECONDS)
        turn = turn.model_copy(update=changes)
        with Session(engine) as session, session.begin():
            chat.save(session, turn)

    if "broken" in message:
        save(question=question)
        save(status=TurnStatus.FACTS_ONLY, answered_at=utc_now(),
             note="My answer didn't hold up against the facts, so here are the facts without it."
        )  # fmt: skip
        return turn
    save(
        question=question,
        own_call=OwnCall(
            choice="P1", drop="P2", confidence=Confidence.MEDIUM,
            view=said("Add Joey Embleton. He is back, and worth far more than Ayo Dosanto.", 0, 1),
            reasons=(said("He went straight back to 34 minutes.", 2),),
            against=said("It was one game, and he may sit when the schedule gets busy.", 2),
        ),
    )  # fmt: skip
    save(
        status=TurnStatus.ANSWERED, answered_at=utc_now(),
        reply=ChatReply(
            case_for=said("You're right that he can miss games.", 2),
            case_against=said("Even so he is worth almost twice as much a game.", 0, 1),
            answer=said("I'd still add him. Missed games are a reason to keep an eye on him, not "
                        "a reason to leave him for someone else.", 0),
            choice="P1", drop="P2", confidence=Confidence.HIGH, changed_because=None,
            agrees=Agreement.NO, take=TakeIdea(player="P1", text=message),
        ),
    )  # fmt: skip
    return turn
