"""The chat with Carter from message to saved answer (ADR 0071), against Postgres. The gateway is
real; its executor and tracer are fakes, so no model is called.

The world is test_tool_outlook's: Thursday 2026-11-05, 31.6 expected for the free agent Player I,
and Players A, B and C on the user's team, B the least of them.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.cli import brain_chat
from fantasy_helper.cli.brain_chat import told
from fantasy_helper.cli.main import app
from fantasy_helper.config import get_settings
from fantasy_helper.domain.chat import ChatTurn, TurnStatus
from fantasy_helper.domain.takes import Horizon, Take
from fantasy_helper.facts import season as season_facts
from fantasy_helper.mcp_server.lookups import lookups
from fantasy_helper.pipeline.chat import (
    ABANDONED,
    NO_ANSWER,
    OFF_TOPIC,
    SUBJECT_LASTS,
    Carter,
    ChatLimits,
    NotYoursError,
    ask,
)
from fantasy_helper.storage.repositories import chat as turns
from fantasy_helper.storage.repositories import takes
from fantasy_helper.storage.tables import (
    BrainAttemptRow,
    ChatTurnRow,
    RecommendationRow,
)
from tests.fake_brain import FakeExecutor, FakeTracer, ok
from tests.integration.test_brain_report import MODEL, At, db, template
from tests.integration.test_daily_recap import CATEGORY_RULES, NOW
from tests.integration.test_tool_outlook import Chat as World

__all__ = ["db", "template"]  # fixtures
pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def from_day_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(season_facts, "FIRST_DAYS", 0)


def read(kind: str = "add", *players: str, same: bool = False, giving: tuple[str, ...] = ()) -> Any:
    return {"kind": kind, "same_subject": same, "players": players, "giving_up": giving}


def said(words: str, *facts: str) -> dict[str, Any]:
    return {"text": words, "facts": facts or ("F1",)}


def own(choice: str | None = "P1", drop: str | None = "P2", **changes: Any) -> dict[str, Any]:
    return {
        "choice": choice, "drop": drop, "view": said("The first view."),
        "reasons": [said("A reason.")], "against": said("A doubt."), "confidence": "high",
    } | changes  # fmt: skip


def reply(choice: str | None = "P1", drop: str | None = "P2", **changes: Any) -> dict[str, Any]:
    return {
        "case_for": said("The case for."), "case_against": said("The case against."),
        "answer": said("The answer."), "choice": choice, "drop": drop, "confidence": "low",
        "changed_because": None, "agrees": "no", "take": None,
    } | changes  # fmt: skip


class Talk(World):
    prompts: list[str]

    def say(
        self, message: str, *script: Any, at: datetime = NOW, turn_id: UUID | None = None,
        day_limit: str = "0.75", user_id: UUID | None = None,
    ) -> ChatTurn:  # fmt: skip
        executor = FakeExecutor(*(ok(s) if isinstance(s, dict) else s for s in script))

        def gateway(room: Decimal) -> Gateway:
            return Gateway(
                executor=executor, tracer=FakeTracer(), budget=Budget(room), model=MODEL,
                effort="medium", sleep=lambda _s: None,
            )  # fmt: skip

        try:
            return ask(
                message, turn_id=turn_id or uuid4(),
                user_id=user_id or self.world.league.user_id, league_id=self.world.league.id,
                carter_=Carter(
                    MODEL, "medium", ChatLimits(Decimal(day_limit), Decimal(15)), gateway
                ),
                look=lookups(self.server(at)), transaction=self.transaction, clock=At(at),
            )  # fmt: skip
        finally:
            self.prompts = [c.prompt for c in executor.calls]
            self.unused = len(executor.script)

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        with Session(self.engine) as session, session.begin():
            yield session

    def rows(self, table: Any, order: Any) -> list[Any]:
        with Session(self.engine) as session:
            return list(session.scalars(select(table).order_by(order)))

    def calls(self) -> list[RecommendationRow]:
        logged = self.rows(RecommendationRow, RecommendationRow.created_at)
        return [r for r in logged if r.dedupe_key.startswith("ai:chat:")]

    def take(self, name: str, words: str, **changes: Any) -> None:
        with self.transaction() as session:
            takes.save(session, Take(
                user_id=self.world.league.user_id, player_id=self.ids[name], text=words,
                created_at=NOW - timedelta(days=2), horizon=Horizon.DAYS_30,
            ).model_copy(update=changes))  # fmt: skip


@pytest.fixture
def talk(db: Any) -> Talk:
    return Talk(db)


def test_a_message_gets_carters_own_call_first_and_then_an_answer(talk: Talk) -> None:
    talk.take("Player I", "A fluke if you ask me")
    talk.take("Player C", "About someone else")
    talk.news("Player I", (2, "Moves in.", "He starts."))
    turn = talk.say("My gut says no on Player I", read("add", "Player I"), own(), reply())

    assert (turn.status, turn.note) == (TurnStatus.ANSWERED, None)
    assert turn.question is not None
    assert turn.question.text == "Compare adding Player I with standing pat."
    assert [p.name for p in turn.question.players] == ["Player I", "Player B", "Player A"]
    facts = [f.text for f in turn.question.facts]
    assert "News on Player I, Thu Nov 5: Moves in. He starts." in facts
    assert (
        "Also on your team: Player C (PG), 28.2 fantasy points expected a game from here on."
        in facts
    )
    assert turn.question.missing == ()

    sort, first, answer = talk.prompts
    assert "My gut says no" in sort
    assert "gut" not in first  # neither the message
    assert "fluke" not in first  # nor the take
    assert "U1: You said: My gut says no on Player I" in answer
    assert "T1: Your take on Player I from November 3: A fluke if you ask me" in answer
    assert "someone else" not in answer
    assert "The first view." in answer

    with talk.transaction() as session:
        assert turns.find(session, turn.user_id, turn.id) == turn
    lines = "\n".join(told(turn, turn.question))
    assert "Before reading what you think: Player I for Player B" in lines
    assert "[call: Player I for Player B, low confidence, agrees with you: no]" in lines


def test_the_first_call_is_logged_beside_what_the_numbers_would_do(talk: Talk) -> None:
    turn = talk.say("Player I?", read("add", "Player I"), own("stay", None), reply("stay", None))
    (row,) = talk.calls()
    assert row.dedupe_key == f"ai:chat:2026-11-05:{turn.id}:first"
    assert (row.claim["moves"], row.expected_value, row.confidence) == ([], 0.0, 0.85)
    assert [m["player_id"] for m in row.baseline_call["moves"]] == [
        str(talk.ids["Player I"]),
        str(talk.ids["Player B"]),
    ]
    assert row.created_at < row.first_tip_utc
    assert row.producer["agent_setup"] == "chat"
    assert [o["name"] for o in row.detail["drops"]] == ["Player B", "Player A"]
    assert row.detail["stood_pat"] is True

    attempts = talk.rows(BrainAttemptRow, BrainAttemptRow.attempt_number)
    assert [a.attempt_number for a in attempts] == [1, 2, 3]
    assert {(a.purpose, a.report_kind, a.fact_sheet_id) for a in attempts} == {("chat", None, None)}
    assert {a.app_run_id for a in attempts} == {turn.id}


def test_an_argument_keeps_the_question_and_the_first_call(talk: Talk) -> None:
    first = talk.say("Player I?", read("add", "Player I"), own(), reply())
    later = NOW + timedelta(minutes=3)
    second = talk.say(
        "He's hurt, I heard", read("add", same=True),
        reply("stay", None, changed_because=said("You told me he is hurt.", "U2")), at=later,
    )  # fmt: skip
    assert second.status is TurnStatus.ANSWERED
    assert second.topic_id == first.id
    assert (second.question, second.own_call) == (None, None)  # held by the first
    assert len(talk.prompts) == 2
    assert "Being discussed: Compare adding Player I" in talk.prompts[0]
    assert "You answered U1: The answer." in talk.prompts[1]
    assert [c.dedupe_key.rsplit(":", 1)[1] for c in talk.calls()] == ["first", "changed"]
    assert talk.calls()[1].expected_value == 0.0

    # Staying changed isn't a second change of mind. Going back is, and has to say why.
    third = talk.say(
        "Sure?", read("add", same=True), reply("stay", None), at=later + timedelta(minutes=1)
    )
    assert third.status is TurnStatus.ANSWERED
    assert len(talk.calls()) == 2
    fourth = talk.say(
        "He's fine", read("add", same=True), reply(),
        reply(changed_because=said("You told me he is fine.", "U4")),
        at=later + timedelta(minutes=2),
    )  # fmt: skip
    assert fourth.status is TurnStatus.ANSWERED
    assert fourth.reply is not None
    assert fourth.reply.changed
    assert len(talk.calls()) == 3


def test_a_player_brought_up_later_gets_facts_too(talk: Talk) -> None:
    talk.say("Player I?", read("add", "Player I"), own(), reply())
    turn = talk.say(
        "Player C is better", read("player", "Player C", "Zed Nobody", same=True),
        reply(), at=NOW + timedelta(minutes=1),
    )  # fmt: skip
    assert turn.status is TurnStatus.ANSWERED
    assert turn.question is not None
    assert [p.id for p in turn.question.players] == ["P1", "P2", "P3", "P4"]
    assert turn.question.choices == ("P1", "stay")  # who there is to choose from stays
    ids = [f.id for f in turn.question.facts]
    assert len(set(ids)) == len(ids)
    assert any(f.text.startswith("Player C, BOS") for f in turn.question.facts)
    assert turn.question.missing == ("facts about Zed Nobody (the app has no such player)",)


def test_talk_that_comes_to_a_decision_gets_a_first_call(talk: Talk) -> None:
    talk.say("I hear Player I starts now", read("player", "Player I"), own(None, None),
             reply(None, None))  # fmt: skip
    turn = talk.say(
        "So should I add him?", read("add", "Player I", same=True), own(), reply(),
        at=NOW + timedelta(minutes=1),
    )  # fmt: skip
    assert turn.status is TurnStatus.ANSWERED
    assert turn.topic_id == turn.id
    assert turn.question is not None
    assert turn.question.choices == ("P1", "stay")
    assert "starts now" not in talk.prompts[1]  # the first call still hasn't heard it
    assert "You said: I hear Player I starts now" in talk.prompts[2]
    assert len(talk.calls()) == 1


def test_a_message_that_got_no_answer_is_heard_the_next_time(talk: Talk) -> None:
    bad = reply(answer=said("Worth 77 a game."))
    first = talk.say("His coach says he starts", read("add", "Player I"), own(), bad, bad)
    assert first.status is TurnStatus.FACTS_ONLY
    turn = talk.say("Try again", read("add", same=True), reply(), at=NOW + timedelta(minutes=1))
    assert turn.status is TurnStatus.ANSWERED
    assert "You said: His coach says he starts" in talk.prompts[1]


def test_only_a_player_of_yours_can_go(talk: Talk) -> None:
    turn = talk.say("I for J?", read("add", "Player I", giving=("Player J",)))
    assert turn.status is TurnStatus.ASKED_BACK
    assert turn.note == "I don't see Player J on your team. Who would you give up?"


def test_an_add_with_nobody_to_drop_is_not_logged(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(season_facts, "FIRST_DAYS", 100)  # too young a season to judge
    turn = talk.say("Player I?", read("add", "Player I"), own(drop=None), reply(drop=None))
    assert turn.status is TurnStatus.ANSWERED
    assert turn.question is not None
    assert turn.question.drops == ()
    assert "who could be dropped (nobody can be judged yet)" in turn.question.missing
    assert talk.calls() == []


def test_an_old_subject_is_not_picked_up_again(talk: Talk) -> None:
    talk.say("Player I?", read("add", "Player I"), own(), reply())
    turn = talk.say(
        "And him?", read("player", "Player A", same=True), own(None, None), reply(None, None),
        at=NOW + SUBJECT_LASTS + timedelta(minutes=1),
    )  # fmt: skip
    assert turn.topic_id == turn.id
    assert "Being discussed: nothing yet" in talk.prompts[0]


def test_an_answer_that_fails_the_checks_gets_one_more_try(talk: Talk) -> None:
    bad = own(view=said("Worth 77 a game."))
    turn = talk.say("Player I?", read("add", "Player I"), bad, own(), reply())
    assert turn.status is TurnStatus.ANSWERED
    assert "In no fact: 77." in talk.prompts[2]

    # The second try can't lean on the list of its own mistakes.
    turn = talk.say("Player I?", read("add", "Player I"), bad, bad, at=NOW + timedelta(minutes=1))
    assert (turn.status, turn.note) == (TurnStatus.FACTS_ONLY, NO_ANSWER)
    assert turn.question is not None  # the facts are still shown
    assert turn.own_call is None
    found = [a.rejections for a in talk.rows(BrainAttemptRow, BrainAttemptRow.created_at)]
    assert found.count({"number": 1}) == 3
    assert len(talk.calls()) == 1


def test_a_subject_without_a_first_call_gets_one_next_time(talk: Talk) -> None:
    bad = own(view=said("Worth 77 a game."))
    talk.say("Player I?", read("add", "Player I"), bad, bad)
    turn = talk.say(
        "Try again", read("add", same=True), own(), reply(), at=NOW + timedelta(minutes=1)
    )
    assert turn.status is TurnStatus.ANSWERED
    assert turn.own_call is not None


def test_it_asks_back_for_free_text_and_stops_paying(talk: Talk) -> None:
    turn = talk.say("Zed?", read("player", "Zed Nobody"))
    assert turn.status is TurnStatus.ASKED_BACK
    assert turn.note == "I can't find Zed Nobody. Who do you mean?"
    turn = talk.say("Write my essay", read("off_topic"), at=NOW + timedelta(minutes=1))
    assert (turn.status, turn.note) == (TurnStatus.ASKED_BACK, OFF_TOPIC)


def test_a_player_on_a_team_is_not_there_to_add(talk: Talk) -> None:
    turn = talk.say("Add Player C?", read("add", "Player C"), own(None, None), reply(None, None))
    assert turn.question is not None
    assert (turn.question.kind.value, turn.question.choices) == ("player", ())
    assert talk.calls() == []


@pytest.mark.parametrize(
    ("reading", "choices", "steps"),
    [
        (read("who_to_add"), ("P1", "stay"), 3),
        (read("who_to_drop"), ("P1", "P2", "stay"), 3),
        (read("start", "Player A", "Player B"), ("P1", "P2"), 3),
        (read("trade", "Player I", giving=("Player A",)), ("P1", "stay"), 3),
        (read("league"), (), 2),
        (read("talk"), (), 2),
    ],
)
def test_every_kind_of_question_has_its_choices(
    talk: Talk, reading: Any, choices: tuple[str, ...], steps: int
) -> None:
    pick = choices[0] if choices else None
    drop = "P2" if reading["kind"] == "who_to_add" else None
    script = [reading, own(pick, drop), reply(pick, drop)] if steps == 3 else [reading, reply(pick)]
    turn = talk.say("A question", *script)
    assert turn.status is TurnStatus.ANSWERED
    assert turn.question is not None
    assert turn.question.choices == choices
    assert turn.question.missing == ()
    assert len(talk.prompts) == steps
    assert len(talk.calls()) == (1 if reading["kind"] == "who_to_add" else 0)


def test_a_categories_league_talks_in_its_own_score(db: Any) -> None:
    talk = Talk(db, CATEGORY_RULES)
    turn = talk.say("Player I?", read("add", "Player I"), own(), reply())
    assert turn.status is TurnStatus.ANSWERED
    assert turn.question is not None
    assert not turn.question.points
    facts = [f.text for f in turn.question.facts]
    assert facts[0].startswith("A categories league. Scoring: PTS, REB")
    assert not any("fantasy points expected" in f for f in facts)
    # The week can't be scored there: it says so once.
    assert len([m for m in turn.question.missing if "changes this week" in m]) == 1
    assert talk.calls()[0].detail["points"] is False


# ------------------------------------------------------------------------------------- the money


def test_nothing_is_asked_once_the_days_money_is_gone(talk: Talk) -> None:
    talk.say("Player I?", read("add", "Player I"), own(), reply())
    spent = sum(a.cost_usd for a in talk.rows(BrainAttemptRow, BrainAttemptRow.created_at))
    assert spent > 0
    later = NOW + timedelta(minutes=1)
    turn = talk.say("More", read("talk"), at=later, day_limit=str(spent))
    assert turn.status is TurnStatus.OVER_LIMIT
    assert talk.prompts == []
    # A room too small for one question asks nothing either.
    turn = talk.say("More", read("talk"), at=later, day_limit=str(spent + Decimal("0.0001")))
    assert turn.status is TurnStatus.OVER_LIMIT
    assert talk.prompts == []
    # The next day has its own, and the month still counts the first.
    turn = talk.say("More", read("off_topic"), at=NOW + timedelta(days=1), day_limit=str(spent + 1))
    assert turn.status is TurnStatus.ASKED_BACK


def test_the_terminal_chat_asks_before_it_sends_anything(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_gateway(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a model call was set up")

    def run(answers: str) -> Any:
        return CliRunner().invoke(app, ["brain", "chat"], input=answers)

    monkeypatch.setenv("DATABASE_URL", talk.engine.url.render_as_string(hide_password=False))
    assert "FH_ANTHROPIC_API_KEY is not set" in run("y\n").output
    monkeypatch.setenv("FH_ANTHROPIC_API_KEY", "made-up")
    monkeypatch.setenv("LANGSMITH_API_KEY", "made-up")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(brain_chat, "make_gateway", no_gateway)
    said_no = run("\n")
    assert said_no.exit_code == 1
    assert "at most $0.75 more today" in said_no.output
    assert "Nothing was sent." in said_no.output

    executor = FakeExecutor(ok(read("off_topic")))
    rooms = []

    def gateway(_settings: Any, effort: str, *, limit: Decimal, **_k: Any) -> Gateway:
        rooms.append(limit)
        return Gateway(
            executor=executor, tracer=FakeTracer(), budget=Budget(limit), model=MODEL,
            effort=effort,
        )  # fmt: skip

    monkeypatch.setattr(brain_chat, "make_gateway", gateway)
    talked = run("y\nWrite my essay\n\n")
    assert talked.exit_code == 0, talked.output
    assert OFF_TOPIC in talked.output
    assert rooms == [Decimal("0.75")]


# ---------------------------------------------------------------------------------- one at a time


def test_the_same_message_sent_again_costs_nothing(talk: Talk) -> None:
    turn_id = uuid4()
    first = talk.say("Player I?", read("add", "Player I"), own(), reply(), turn_id=turn_id)
    again = talk.say("Player I?", turn_id=turn_id)
    assert again == first
    assert talk.prompts == []
    with pytest.raises(NotYoursError):
        talk.say("Something else", turn_id=turn_id)
    with pytest.raises(NotYoursError):
        talk.say("Player I?", user_id=uuid4())


def test_a_second_message_waits_for_the_first(talk: Talk) -> None:
    league = talk.world.league
    with talk.transaction() as session:
        stuck = ChatTurn(
            id=(sid := uuid4()), topic_id=sid, user_id=league.user_id, league_id=league.id,
            created_at=NOW, message="One",
        )  # fmt: skip
        turns.open_turn(session, stuck)
    with pytest.raises(turns.BusyError):
        talk.say("Two", at=NOW + timedelta(minutes=1))
    # One whose process died doesn't block the chat for good.
    turn = talk.say("Two", read("off_topic"), at=NOW + ABANDONED + timedelta(seconds=1))
    assert turn.status is TurnStatus.ASKED_BACK
    with talk.transaction() as session:
        dead = turns.find(session, league.user_id, stuck.id)
        assert dead is not None
        assert dead.status is TurnStatus.FAILED
        with pytest.raises(turns.TurnClosedError):
            turns.save(session, stuck)


def test_whatever_breaks_the_turn_is_closed(talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("secret words")

    def interrupted(*_a: Any, **_k: Any) -> Any:
        raise KeyboardInterrupt

    gather = "fantasy_helper.pipeline.chat.chat_facts.gather"
    monkeypatch.setattr(gather, interrupted)
    with pytest.raises(KeyboardInterrupt):
        talk.say("Player I?", read("add", "Player I"))
    monkeypatch.setattr(gather, broken)  # and the next message isn't refused as busy
    turn = talk.say("Player I?", read("add", "Player I"))
    assert turn.status is TurnStatus.FAILED
    assert "secret" not in (turn.note or "")
    monkeypatch.undo()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE chat_turns SET message = 'I never said that'",
        "UPDATE chat_turns SET own_call = NULL",
        "UPDATE chat_turns SET note = 'x'",
        "DELETE FROM chat_turns",
    ],
)
def test_a_finished_turn_is_never_rewritten(talk: Talk, statement: str) -> None:
    talk.say("Player I?", read("add", "Player I"), own(), reply())
    with pytest.raises(DBAPIError, match="never rewritten"), talk.transaction() as session:
        session.execute(text(statement))
    assert len(talk.rows(ChatTurnRow, ChatTurnRow.created_at)) == 1


def test_a_first_call_cannot_change_while_the_turn_is_open(talk: Talk) -> None:
    league = talk.world.league
    with talk.transaction() as session:
        turn = ChatTurn(
            id=(tid := uuid4()), topic_id=tid, user_id=league.user_id, league_id=league.id,
            created_at=NOW, message="One",
        )  # fmt: skip
        turns.open_turn(session, turn)
        session.execute(text('UPDATE chat_turns SET own_call = \'{"choice": "P1"}\''))
    with pytest.raises(DBAPIError, match="never rewritten"), talk.transaction() as session:
        session.execute(text('UPDATE chat_turns SET own_call = \'{"choice": "stay"}\''))
