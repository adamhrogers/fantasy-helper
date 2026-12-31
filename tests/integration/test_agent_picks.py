"""Claude's own add of the day (ADR 0067), against Postgres. The gateway is real; its executor and
tracer are fakes, so no model is called.

The world is test_stream_calls': the morning of Thursday 2026-11-05. The free agents the platform
knows are Filler 1 (60 points on Thursday), Filler 2 (20) and Player I (30 on both days).
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.gateway import ErrorKind, Gateway
from fantasy_helper.domain.brain_attempts import AttemptPurpose
from fantasy_helper.domain.league import League
from fantasy_helper.domain.picks import PickSheet
from fantasy_helper.domain.ports import Clock
from fantasy_helper.domain.recommendations import Action, CallType
from fantasy_helper.engine.distributions import DAY_TO_DAY_PLAYS
from fantasy_helper.facts import picks as pick_facts
from fantasy_helper.facts.picks import load_pick
from fantasy_helper.pipeline.agent_picks import PickStep, add_agent_picks
from fantasy_helper.pipeline.brain_report import TIP_OFF_PASSED
from fantasy_helper.pipeline.daily import DailyResult
from fantasy_helper.pipeline.ingest import IngestReport
from fantasy_helper.storage.repositories import nba
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import (
    InjuryObservationRow,
    PlayerGameStatRow,
    PlayerNewsRow,
    PlayerRow,
    RecommendationRow,
)
from tests.fake_brain import FakeExecutor, FakeTracer, err, ok
from tests.integration.test_brain_report import MODEL, At, Morning, db, template
from tests.integration.test_daily_recap import CATEGORY_RULES, NOW, TUE
from tests.integration.test_season_adds import breakout_world

__all__ = ["db", "template"]  # fixtures
pytestmark = pytest.mark.db


class Picks(Morning):
    """The morning, with the pick step on top of the engine's committed run."""

    def question(self, now: Any = NOW) -> PickSheet:
        with Session(self.engine) as session:
            return sheet_for(session, self.world.league, now)

    def answer(self, name: str = "Player I", **changes: Any) -> dict[str, Any]:
        option = next(o for o in self.question().options if o.name == name)
        return {
            "pick": option.id,
            "reasons": [{"text": "He plays twice.", "facts": [option.facts[1].id]}],
            "against": {"text": "He has played little.", "facts": [option.facts[2].id]},
            "confidence": "medium",
        } | changes

    def pick(
        self, *script: Any, clock: Clock | None = None, limit: str = "1.00",
        tracer: FakeTracer | None = None, times: int = 1, transaction: Any = None,
    ) -> tuple[PickStep, FakeExecutor]:  # fmt: skip
        executor = FakeExecutor(*(ok(s) if isinstance(s, dict) else s for s in script))

        def gateway(spent: Decimal) -> Gateway:
            self.spent.append(spent)
            return Gateway(
                executor=executor, tracer=tracer or FakeTracer(),
                budget=Budget(Decimal(limit), already_spent=spent), model=MODEL, effort="medium",
                sleep=lambda _s: None,
            )  # fmt: skip

        step = add_agent_picks(
            DailyResult(ingest=IngestReport(), leagues=[self.out] * times),
            run_id=uuid4(), model=MODEL, effort="medium",
            transaction=transaction or self.transaction, make_gateway=gateway,
            clock=clock or At(),
        )  # fmt: skip
        return step, executor

    def rows(self) -> list[RecommendationRow]:
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(RecommendationRow).where(RecommendationRow.dedupe_key.like("ai:pick:%"))
                )
            )


def sheet_for(session: Session, league: League, now: Any = NOW) -> PickSheet:
    sheet = load_pick(
        session, league, now=now, box_scores=nba.box_scores(session, league.season)
    )  # fmt: skip
    assert sheet is not None
    return sheet


@pytest.fixture
def picks(db: Any) -> Picks:
    return Picks(db)


@pytest.fixture
def session(engine: Any):  # type: ignore[no-untyped-def]
    with Session(engine) as session, session.begin():
        yield session
        session.rollback()


def test_a_pick_is_logged_beside_the_numbers_and_shown_on_the_screen(picks: Picks) -> None:
    step, executor = picks.pick(picks.answer("Filler 2"))

    assert step.problems() == []
    assert (step.due, step.made, step.reused, step.agreed) == (1, 1, 0, 0)
    assert len(executor.calls) == 1
    (row,) = picks.rows()
    assert row.call_type == CallType.ADD_DROP.value
    assert row.dedupe_key == "ai:pick:2026-11-05:add"
    offered = {o["name"]: o for o in row.detail["offered"]}
    assert list(offered) == ["Filler 1", "Filler 2", "Player I"]
    assert row.claim["moves"] == [
        {"action": Action.ADD.value, "player_id": offered["Filler 2"]["player_id"]}
    ]
    numbers = picks.question().numbers_pick  # 60 or 60: the tie goes to the lower id
    assert row.baseline_call["moves"] == [
        {"action": Action.ADD.value, "player_id": str(numbers.player_id)}
    ]
    assert row.expected_value == 20.0
    assert row.confidence == 0.70
    assert row.producer["agent_setup"] == "pick"
    assert row.created_at < row.first_tip_utc == row.outcome_window_start

    report = picks.saved()
    assert report == picks.out.report  # the page and the push get it too
    assert report.id == picks.engine_report.id
    assert report.cards == picks.engine_report.cards  # nothing of the engine's changes
    assert report.screen is not None
    agent = report.screen.agent
    assert agent is not None
    assert agent.recommendation_id == row.id
    assert (agent.pick.name, agent.numbers.name) == ("Filler 2", numbers.name)
    assert (agent.pick.projected, agent.pick.games, agent.confidence) == (20.0, 2, "medium")
    assert (agent.offered, agent.considered, agent.unmatched) == (3, 3, 38)
    assert agent.reasons[0].text == "He plays twice."
    assert agent.reasons[0].facts[0].startswith("Projected fantasy points from Nov 5 to Nov 11")

    (attempt,) = picks.attempts()
    assert attempt.purpose == AttemptPurpose.PICK.value
    assert (attempt.rejections, attempt.rules_version, attempt.draft) == ({}, "pick-2", None)
    assert row.detail["attempt_id"] == str(attempt.id)
    assert step.cost == attempt.cost_usd > 0


def test_a_rerun_shows_the_logged_pick_for_free_whatever_it_would_say_now(picks: Picks) -> None:
    picks.pick(picks.answer())
    first = picks.saved()
    with picks.transaction() as session:
        saved_reports.save(session, picks.engine_report)
    picks.out.report = picks.engine_report

    step, executor = picks.pick()  # nothing scripted: a call would fail

    assert (step.made, step.reused, step.cost, executor.calls) == (1, 1, Decimal(0), [])
    assert picks.saved().screen == first.screen
    assert len(picks.rows()) == len(picks.attempts()) == 1
    assert picks.spent == [Decimal(0), picks.attempts()[0].cost_usd]


def test_the_words_and_the_picks_share_one_limit(picks: Picks) -> None:
    picks.step(picks.draft("m1"))
    step, executor = picks.pick(picks.answer(), limit="0.01")
    assert executor.calls == []
    assert "over_budget" in step.problems()[0]
    assert picks.spent[1] == picks.attempts()[0].cost_usd > 0
    # And Claude's words are still on the report: the pick step only ever adds to it.
    assert not picks.saved().engine_only


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        (err(ErrorKind.TIMEOUT), "the model call ended: timeout"),
        (ok({}, stop="refusal"), "the model call ended: refusal"),
        ({"pick": "P9"}, "the answer failed the checks (unknown_player 1)"),
        (
            {"reasons": [{"text": "He scores 48.7 a game.", "facts": ["F2"]}]},
            "the answer failed the checks (number 1)",
        ),
    ],
    ids=["timeout", "refusal", "nobody offered", "a number from nowhere"],
)
def test_no_pick_leaves_the_report_alone_and_says_why(picks: Picks, reply: Any, why: str) -> None:
    step, executor = picks.pick(picks.answer(**reply) if isinstance(reply, dict) else reply)
    assert step.made == 0
    assert step.problems() == [f"Claude's own add is missing in 1 league: {why}"]
    assert len(executor.calls) == len(picks.attempts()) == 1  # one question, no rewrite
    picks.assert_engine_report_stands()


def test_agreeing_with_the_numbers_is_counted(picks: Picks) -> None:
    step, _ = picks.pick(picks.answer(picks.question().numbers_pick.name))
    assert (step.made, step.agreed) == (1, 1)
    assert "1 the same as the numbers'" in step.detail()


def test_nothing_is_logged_once_the_next_game_has_started(picks: Picks) -> None:
    tip = picks.question().first_tip_utc

    class Late(Clock):
        """Morning when Claude is asked, after tip-off when it has answered."""

        asked = 0

        def now(self) -> Any:
            self.asked += 1
            return NOW if self.asked == 1 else tip

    step, _ = picks.pick(picks.answer(), clock=Late())
    assert TIP_OFF_PASSED in step.problems()[0]
    picks.assert_engine_report_stands()


def test_a_second_league_of_the_season_uses_the_same_box_scores(picks: Picks) -> None:
    # The same league twice: its first answer is refused, so the second asks again.
    step, executor = picks.pick(picks.answer(pick="P9"), picks.answer(), times=2)
    assert step.missing == {"the answer failed the checks (unknown_player 1)": 1}
    assert (step.made, len(executor.calls)) == (1, 2)


def test_a_pick_that_was_not_saved_is_not_shown(picks: Picks) -> None:
    @contextmanager
    def dropped() -> Iterator[Session]:
        with picks.transaction() as session:
            yield session
            if session.scalars(select(RecommendationRow.id).where(
                RecommendationRow.dedupe_key.like("ai:pick:%")
            )).first():  # fmt: skip
                raise ConnectionError("lost at commit")

    step, _ = picks.pick(picks.answer(), transaction=dropped)
    assert step.missing == {"it broke (ConnectionError)": 1}
    assert picks.rows() == []
    picks.assert_engine_report_stands()


def test_a_league_on_hold_is_not_asked_about(picks: Picks) -> None:
    from fantasy_helper.domain.holds import Hold

    picks.out.held = (next(iter(Hold)),)
    step, executor = picks.pick()
    assert (step.due, step.problems(), executor.calls) == (0, [], [])


# ------------------------------------------------------------------------------ the question


def named(session: Session, name: str) -> Any:
    return session.scalars(select(PlayerRow.id).where(PlayerRow.full_name == name)).one()


def test_a_categories_league_is_asked_in_its_own_score_and_says_who_is_left_out(
    session: Session,
) -> None:
    world = breakout_world(session, scoring=CATEGORY_RULES)
    sheet = sheet_for(session, world.league)
    assert not sheet.points
    assert sheet.left_out.hurt == 1  # Filler 2
    assert [o.name for o in sheet.options] == ["Filler 1", "Filler 3", "Player I"]
    assert sheet.numbers_pick.name == "Player I"
    assert sheet.numbers_pick.projected > 0
    assert "category score" in sheet.numbers_pick.facts[1].text
    assert "no projection" in sheet.options[0].facts[1].text  # said, not shown as a 0


@pytest.mark.parametrize("scoring", [None, CATEGORY_RULES])
def test_a_day_to_day_players_games_count_at_his_chance_to_play(
    session: Session, scoring: Any
) -> None:
    world = breakout_world(session, **({"scoring": scoring} if scoring else {}))
    before = {o.name: o for o in sheet_for(session, world.league).options}
    assert not any("already count" in f.text for o in before.values() for f in o.facts)
    session.add(InjuryObservationRow(
        player_id=world.players["I"], provider="sleeper", status="day_to_day", note="Ankle",
        observed_at=NOW - timedelta(hours=1),
    ))  # fmt: skip
    session.flush()

    sheet = sheet_for(session, world.league)
    after = {o.name: o for o in sheet.options}
    i = after["Player I"]
    assert i.projected == pytest.approx(before["Player I"].projected * DAY_TO_DAY_PLAYS)
    assert i.games == before["Player I"].games
    line = i.facts[1].text
    assert f": {i.projected:.1f}, games: 2." in line
    assert line.endswith(
        "These numbers already count each game at 76% of its projection, because he is listed day "
        "to day and may sit."
    )
    others = [n for n in after if n != "Player I"]
    assert [after[n].projected for n in others] == [before[n].projected for n in others]
    assert not any("already count" in f.text for n in others for f in after[n].facts)


def test_the_numbers_pick_and_the_record_count_the_chance_too(picks: Picks) -> None:
    before = picks.question()
    first = before.numbers_pick  # tied with another at 60
    with Session(picks.engine) as session, session.begin():
        session.add(InjuryObservationRow(
            player_id=first.player_id, provider="sleeper", status="day_to_day", note="Ankle",
            observed_at=NOW - timedelta(hours=1),
        ))  # fmt: skip
    now = picks.question().numbers_pick
    assert (now.player_id != first.player_id, now.projected) == (True, first.projected)
    picks.pick(picks.answer(first.name))
    (row,) = picks.rows()
    assert row.expected_value == pytest.approx(60 * DAY_TO_DAY_PLAYS)
    assert row.baseline_call["moves"][0]["player_id"] == str(now.player_id)


def test_what_is_known_about_a_player_is_told_and_nothing_from_later(session: Session) -> None:
    world = breakout_world(session)
    mate, i = named(session, "Filler 3"), world.players["I"]
    session.add(InjuryObservationRow(
        player_id=mate, provider="sleeper", status="out", note="Knee",
        observed_at=NOW - timedelta(hours=1),
    ))  # fmt: skip
    for row in session.scalars(
        select(PlayerGameStatRow).where(PlayerGameStatRow.player_id == mate)
    ):
        row.minutes = 31.0
    for n, (hours, headline) in enumerate(((2, "Moves\ninto the lineup."), (-2, "From later"))):
        session.add(PlayerNewsRow(
            provider="rotowire", external_id=f"n{n}", player_id=i, season=2027, headline=headline,
            body="word " * 200, published_at=NOW - timedelta(hours=hours),
            modified_at=NOW, first_seen_at=NOW,
        ))  # fmt: skip
    session.flush()
    facts = [f.text for o in sheet_for(session, world.league).options for f in o.facts
             if o.name == "Player I"]  # fmt: skip
    assert "Teammate Filler 3: out (Knee), averages 31 minutes, team games missed in a row: 0." in (
        facts
    )
    (note,) = (f for f in facts if f.startswith("News"))
    assert note.startswith("News, Nov 5: Moves into the lineup. word word")
    assert note.endswith("...")
    assert len(note) < 700


def test_the_offer_is_the_best_projected_then_the_hottest(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = breakout_world(session)
    monkeypatch.setattr(pick_facts, "BY_NUMBERS", 1)
    # Player I leads on projection. Of the rest, only Filler 1 gets two games this week.
    session.add(PlayerGameStatRow(
        player_id=named(session, "Filler 1"), game_id=world.game_ids[TUE], season=2027,
        game_date=TUE, scoring_period=2, team="BOS", played=True, pts=9.0,
    ))  # fmt: skip
    session.flush()
    sheet = sheet_for(session, world.league)
    assert [o.name for o in sheet.options] == ["Filler 1", "Player I"]
    assert sheet.considered == 3


def test_the_question_never_reads_a_take() -> None:
    """Claude's pick is its own, made before it hears the user's (ADR 0067)."""
    for module in ("facts/picks.py", "brain/picks.py", "pipeline/agent_picks.py"):
        source = (pick_facts.__file__).replace("facts/picks.py", module)
        with open(source) as f:
            code = re.sub(r'""".*?"""', "", f.read(), flags=re.DOTALL)
        assert "takes" not in code, module
