"""The chat's two routes (ADR 0072), against Postgres. The turns come from the real `ask` on
`test_chat`'s world, with a pretend Claude."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from fantasy_helper.api import app as api
from fantasy_helper.api.auth import TokenVerifier
from fantasy_helper.api.chat import ChatService
from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.cli import carter
from fantasy_helper.config import Settings
from fantasy_helper.domain.chat import ABANDONED, ChatTurn, NotYoursError, TurnStatus
from fantasy_helper.domain.users import Role
from fantasy_helper.pipeline.chat import NO_ANSWER, OFF_TOPIC, Carter, ChatLimits
from fantasy_helper.storage.repositories import chat as turns
from fantasy_helper.storage.tables import PlayerExternalIdRow, UserRow
from tests.fake_brain import FakeExecutor, FakeTracer, ok
from tests.integration.test_api import ISSUER, KEY, bearer
from tests.integration.test_brain_report import MODEL, db, template
from tests.integration.test_chat import Talk, from_day_one, own, read, reply, said, talk
from tests.integration.test_daily_recap import NOW

__all__ = ["db", "from_day_one", "talk", "template"]  # fixtures
pytestmark = pytest.mark.db


class Phone:
    """The owner's app on the talk's world. `script` is what the pretend Claude says next."""

    def __init__(self, talk: Talk, *, on: bool = True, role: Role = Role.OWNER) -> None:
        self.talk, self.script = talk, list[Any]()
        self.league = str(talk.world.league.id)
        self.asked: list[str] = []
        with Session(talk.engine) as session, session.begin():
            user = session.get_one(UserRow, talk.world.league.user_id)
            user.role = role.value
            self.headers = bearer(uuid4(), user.email)
        self.client = TestClient(
            api.create_app(
                Settings(),
                verifier=TokenVerifier(issuer=ISSUER, key_for=lambda _t: KEY.public_key()),
                engine_factory=lambda: talk.engine,
                chat=ChatService(self.answer, Decimal("0.75"), Decimal(15)) if on else None,
            )
        )

    def answer(
        self, engine: Engine, *, message: str, turn_id: UUID, user_id: UUID, league_id: UUID
    ) -> ChatTurn:
        assert engine is self.talk.engine
        self.asked.append(message)
        if league_id != self.talk.world.league.id:
            raise NotYoursError
        at = NOW + timedelta(minutes=len(self.asked))
        return self.talk.say(message, *self.script, turn_id=turn_id, user_id=user_id, at=at)

    def say(self, message: str, *script: Any, **changes: Any) -> Any:
        self.script = list(script)
        url = f"/v1/chat/{changes.pop('turn_id', uuid4())}"
        body = {"league_id": self.league, "message": message} | changes
        with self.client as client:
            return client.put(url, json=body, headers=self.headers)

    def read(self, league: str | None = None) -> Any:
        params = {"league_id": league or self.league}
        with self.client as client:
            return client.get("/v1/chat", params=params, headers=self.headers)

    def me(self) -> Any:
        with self.client as client:
            return client.get("/v1/me", headers=self.headers).json()


@pytest.fixture(autouse=True)
def that_thursday(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "utc_now", lambda: NOW)


def test_an_answer_comes_with_names_photos_and_what_it_rests_on(talk: Talk) -> None:
    phone = Phone(talk)
    with Session(talk.engine) as session, session.begin():
        session.merge(PlayerExternalIdRow(source="espn", external_id="77",
                                          player_id=talk.ids["Player I"], match_method="primary")
        )  # fmt: skip
    idea = {"player": "P1", "text": "He is a fluke."}
    sent = phone.say("I think he is a fluke", read("add", "Player I"), own(), reply(take=idea))
    assert sent.status_code == 200
    turn = sent.json()
    assert (turn["status"], turn["message"]) == ("answered", "I think he is a fluke")
    first, answer = turn["first"], turn["reply"]
    assert first["view"]["text"] == "The first view."
    assert first["view"]["facts"][0].startswith(
        "A points league."
    )  # the fact itself, not its number
    him = answer["call"]["player"]
    assert (him["id"], him["name"]) == (str(talk.ids["Player I"]), "Player I")
    assert him["espn_id"] is not None
    assert first["call"] == answer["call"]
    assert answer["call"]["words"] == "Add Player I, drop Player B"
    assert answer["take"] == {"player": him, "text": "He is a fluke."}
    assert (answer["agrees"], answer["changed_because"]) == ("no", None)

    chat = phone.read().json()
    assert chat["turns"] == [turn]
    assert chat["today_usd"] == chat["month_usd"] > 0
    assert (chat["day_limit_usd"], chat["month_limit_usd"]) == (0.75, 15)


@pytest.mark.parametrize(
    ("asked", "choice", "drop", "does", "words"),
    [
        (read("add", "Player I"), "stay", None, "stay", "Stand pat"),
        (read("start", "Player A", "Player B"), "P2", None, "start", "Start Player B"),
        (read("trade", "Player I", giving=("Player A",)), "P1", None, "trade", "Make the trade"),
        (read("trade", "Player I", giving=("Player A",)), "stay", None, "stay",
         "Turn the trade down"),
        (read("who_to_drop"), "stay", None, "stay", "Drop nobody"),
    ],
)  # fmt: skip
def test_each_kind_of_call_is_put_in_words(
    talk: Talk, asked: Any, choice: str, drop: str | None, does: str, words: str
) -> None:
    turn = Phone(talk).say("Well?", asked, own(choice, drop), reply(choice, drop)).json()
    assert turn["status"] == "answered", turn["note"]
    assert (turn["reply"]["call"]["does"], turn["reply"]["call"]["words"]) == (does, words)


def test_a_question_with_nothing_to_choose_has_no_call(talk: Talk) -> None:
    turn = Phone(talk).say(
        "What of him?", read("player", "Player I"), own(None, None), reply(None, None)
    )
    assert (turn.json()["first"]["call"], turn.json()["reply"]["call"]) == (None, None)


def test_a_follow_up_is_read_with_the_question_it_goes_on_about(talk: Talk) -> None:
    phone = Phone(talk)
    phone.say("Add him?", read("add", "Player I"), own(), reply())
    phone.say("Why though?", read("add", "Player I", same=True), reply())
    earlier, later = phone.read().json()["turns"]
    assert earlier["message"] == "Add him?"
    assert later["first"] is None  # made and shown once
    assert later["reply"]["call"] == earlier["reply"]["call"] != None  # noqa: E711


def test_the_facts_come_alone_when_no_answer_held_up(talk: Talk) -> None:
    bad = own(view=said("He scores 99.9 a game."))
    turn = Phone(talk).say("Add him?", read("add", "Player I"), bad, bad).json()
    assert (turn["status"], turn["note"], turn["reply"]) == ("facts_only", NO_ANSWER, None)
    assert any(fact.startswith("Player I") for fact in turn["facts"])


def test_the_same_message_sent_again_is_answered_once(talk: Talk) -> None:
    phone, again = Phone(talk), uuid4()
    first = phone.say("Add him?", read("add", "Player I"), own(), reply(), turn_id=again)
    assert phone.say("Add him?", turn_id=again).json() == first.json()
    assert len(phone.read().json()["turns"]) == 1
    # The same id with other words is another message.
    assert phone.say("Drop him?", turn_id=again).status_code == 404


def test_the_app_and_the_terminal_reach_carter_the_same_way(talk: Talk) -> None:
    script = FakeExecutor(ok(read("off_topic")))
    gateway = Gateway(executor=script, tracer=FakeTracer(), budget=Budget(Decimal(1)), model=MODEL,
                      effort="medium")  # fmt: skip
    limits = ChatLimits(Decimal(1), Decimal(1))
    turn = carter.answer(
        Carter(MODEL, "medium", limits, lambda _room: gateway), talk.engine, message="Buy gold?",
        turn_id=uuid4(), user_id=talk.world.league.user_id, league_id=talk.world.league.id,
    )  # fmt: skip
    assert (turn.status, turn.note) == (TurnStatus.ASKED_BACK, OFF_TOPIC)


def open_turn(talk: Talk, at: datetime) -> ChatTurn:
    turn_id = uuid4()
    turn = ChatTurn(
        id=turn_id, topic_id=turn_id, user_id=talk.world.league.user_id,
        league_id=talk.world.league.id, created_at=at, message="Hello?",
    )  # fmt: skip
    with talk.transaction() as session:
        turns.open_turn(session, turn)
    return turn


def test_a_message_on_its_way_is_shown_and_blocks_another(talk: Talk) -> None:
    open_turn(talk, NOW - timedelta(minutes=1))
    phone = Phone(talk)
    assert [t["status"] for t in phone.read().json()["turns"]] == ["open"]
    assert phone.say("And him?", read("talk")).status_code == 409


def test_a_message_whose_server_died_is_shown_as_cut_off(talk: Talk) -> None:
    open_turn(talk, NOW - ABANDONED - timedelta(seconds=1))
    (turn,) = Phone(talk).read().json()["turns"]
    assert (turn["status"], turn["note"]) == ("failed", "It was cut off.")


def test_it_is_only_there_when_switched_on_and_for_the_owner(talk: Talk) -> None:
    assert Phone(talk).me()["chat"] is True


@pytest.mark.parametrize(("on", "role"), [(False, Role.OWNER), (True, Role.BETA)])
def test_nobody_else_finds_a_chat(talk: Talk, on: bool, role: Role) -> None:
    phone = Phone(talk, on=on, role=role)
    assert phone.me()["chat"] is False
    assert phone.read().status_code == phone.say("Hi").status_code == 404
    assert phone.asked == []  # nothing was sent to Claude


def test_it_needs_a_sign_in_a_league_of_ones_own_and_a_plain_message(talk: Talk) -> None:
    phone = Phone(talk)
    for message in ("", "  ", "two\nlines", "nul\x00", "x" * 2001):
        assert phone.say(message).status_code == 422
    assert phone.asked == []
    assert phone.read(str(uuid4())).status_code == 404
    assert phone.say("Hi", league_id=str(uuid4())).status_code == 404
    phone.headers = {}
    assert phone.read().status_code == phone.say("Hi").status_code == 401
