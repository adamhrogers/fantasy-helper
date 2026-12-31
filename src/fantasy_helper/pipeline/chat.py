"""One message to Carter, from start to finish (ADR 0071).

    save the message -> sort it into a kind and names -> gather the facts, in code
    -> Carter's own call, before it sees the message or a take: saved, and logged if it's an add
    -> the reply, with the message, the takes and that first call: saved, and a change logged too

A message that goes on about the same subject skips the middle: it keeps the question, the facts
and the first call. Each step is saved as it ends, so what was paid for is never lost. `ask` always
closes the turn, and logs kinds and counts only: never the message, an answer or a name.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from fantasy_helper.brain import chat as carter
from fantasy_helper.brain.gateway import Attempt, BrainRequest, Outcome
from fantasy_helper.brain.graph import RunsRequests
from fantasy_helper.domain.brain_attempts import AttemptPurpose
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.chat import (
    ChatKind,
    ChatQuestion,
    ChatReading,
    ChatReply,
    ChatTurn,
    Lookup,
    OwnCall,
    OwnCallAnswer,
    ReplyAnswer,
    TurnStatus,
    Verdict,
)
from fantasy_helper.domain.league import League
from fantasy_helper.domain.ports import Clock, SystemClock
from fantasy_helper.domain.projections import ProjectionScope, Provider
from fantasy_helper.domain.takes import SavedTake
from fantasy_helper.identity.names import normalize_name
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline import chat_facts
from fantasy_helper.pipeline.brain_report import Transaction
from fantasy_helper.pipeline.writer_runs import gateway_record
from fantasy_helper.registry.ai_calls import AiSource, CallOwner
from fantasy_helper.registry.chat_calls import (
    CallBasis,
    Stage,
    log_chat_call,
    worth_logging,
)
from fantasy_helper.storage.repositories import (
    brain_attempts,
    league_data,
    leagues,
    nba,
    players,
    takes,
)
from fantasy_helper.storage.repositories import chat as turns

log = get_logger(__name__)

SUBJECT_LASTS = timedelta(hours=6)  # then its facts are too old to go on from
TURN_SECONDS = 240.0  # the caller's gateway stops here
ABANDONED = timedelta(minutes=6)  # longer than any turn can take
TRIES = 2  # an answer that fails the checks is asked for once more
EARLIER = 6  # messages back in a subject that the reply sees

OFF_TOPIC = "I only talk basketball. Ask me about your team, a player or a move."
NO_ANSWER = "My answer didn't hold up against the facts, so here are the facts without it."
STOPPED = "I couldn't finish that one. Nothing you wrote is lost: send it again."


@dataclass(frozen=True)
class ChatLimits:
    day_usd: Decimal
    month_usd: Decimal


@dataclass(frozen=True)
class ChatSpend:
    """What the chat has cost, in US dollars, over all of the user's leagues."""

    today: Decimal
    month: Decimal

    def left(self, limits: ChatLimits) -> Decimal:
        return max(min(limits.day_usd - self.today, limits.month_usd - self.month), Decimal(0))


@dataclass(frozen=True)
class Carter:
    """How the chat reaches Claude and what it may spend. `make_gateway` takes the most this turn
    may cost."""

    model: str
    effort: str
    limits: ChatLimits
    make_gateway: Callable[[Decimal], RunsRequests]


class NotYoursError(ValueError):
    """The league isn't this user's, or the turn's id is taken by another message."""


class _EndTurn(Exception):  # noqa: N818 (an early end, not an error)
    def __init__(self, status: TurnStatus, note: str) -> None:
        super().__init__(note)
        self.status, self.note = status, note


def spend(session: Session, user_id: UUID, now: datetime) -> ChatSpend:
    ids = [lg.id for lg in leagues.list_for_user(session, user_id)]
    return ChatSpend(*brain_attempts.chat_spend(session, _day(now), ids))


def ask(
    message: str,
    *,
    turn_id: UUID,
    user_id: UUID,
    league_id: UUID,
    carter_: Carter,
    look: Lookup,
    transaction: Transaction,
    clock: Clock | None = None,
) -> ChatTurn:
    """Answer one message. The same `turn_id` sent again gives the saved turn back and costs
    nothing. Raises `BusyError` while another message is being answered, and `NotYoursError`;
    after that every way it can end is a status on the turn."""
    clock = clock or SystemClock()
    now = clock.now()
    turn = ChatTurn(
        id=turn_id, topic_id=turn_id, user_id=user_id, league_id=league_id, created_at=now,
        message=message,
    )  # fmt: skip
    with transaction() as session:
        league = leagues.get_for_user(session, user_id, league_id)
        if league is None:
            raise NotYoursError("no such league")
        if (saved := turns.find(session, user_id, turn_id)) is not None:
            if (saved.message, saved.league_id) != (message, league_id):
                raise NotYoursError("that id belongs to another message")
            return saved
        turns.close_abandoned(session, user_id, before=now - ABANDONED, now=now)
        turns.open_turn(session, turn)
        # After the message is in: from here no other turn of this user's can spend.
        left = spend(session, user_id, now).left(carter_.limits)
        before = turns.latest_topic(session, user_id, league_id, since=now - SUBJECT_LASTS)
    work = _Turn(turn, league, before, carter_, look, transaction, clock)
    try:
        if left <= 0:
            raise _EndTurn(TurnStatus.OVER_LIMIT, _over(carter_.limits))
        work.answer(carter_.make_gateway(left))
    except _EndTurn as end:
        work.close(end.status, end.note)
    except BaseException as exc:
        log.error("chat_turn_failed", error_type=type(exc).__name__)
        work.close(TurnStatus.FAILED, STOPPED)
        if not isinstance(exc, Exception):
            raise  # Ctrl-C: the turn is closed, so the next message isn't refused as busy
    return work.turn


@dataclass(frozen=True)
class _Said:
    """A call to log: Carter's first, or one it changed to."""

    stage: Stage
    question: ChatQuestion
    call: OwnCall | ChatReply
    source: AiSource


@dataclass
class _Turn:
    turn: ChatTurn
    league: League
    before: list[ChatTurn]  # the subject last discussed, oldest first
    carter: Carter
    look: Lookup
    transaction: Transaction
    clock: Clock
    talked: list[ChatTurn] = field(default_factory=list)  # what was said before this message
    attempts: int = 0
    names: frozenset[str] = field(default_factory=frozenset)

    # ---------------------------------------------------------------------------------- the steps

    def answer(self, gateway: RunsRequests) -> None:
        reading = self.read(gateway)
        if reading.kind is ChatKind.OFF_TOPIC:
            raise _EndTurn(TurnStatus.ASKED_BACK, OFF_TOPIC)
        if not reading.same_subject:
            self.before = []
        self.talked = self.before
        if self.before and not _still_asks(_question(self.before), reading):
            # The talk came to a decision, or to another one: a new question and a new first
            # call, and Carter still hears what was said on the way there.
            self.before = []
        question = self.question(reading)
        own = next((t.own_call for t in self.before if t.own_call is not None), None)
        with self.transaction() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            self.names = players.known_names(session).players
        if own is None and question.kind.own_call_first:
            own = self.own(gateway, question)
        self.reply(gateway, question, own)

    def read(self, gateway: RunsRequests) -> ChatReading:
        subject = chat_facts.subject(_question(self.before)) if self.before else None
        request = carter.read_request(self.turn.message, subject=subject, **self._tags())
        answer, _ = self._once(gateway, request, None)
        assert isinstance(answer, ChatReading)  # noqa: S101 (the request's schema)
        return answer

    def question(self, reading: ChatReading) -> ChatQuestion:
        """The subject's question with any new player in it, or a new one with its facts."""
        tools = {"league_id": str(self.league.id)}
        if self.before:
            earlier = _question(self.before)
            question = chat_facts.also(earlier, reading, self.look, **tools)
            self._save(
                topic_id=self.before[0].id, question=None if question is earlier else question
            )
            return question
        try:
            question = chat_facts.gather(reading, self.look, **tools)
        except chat_facts.WhoIsThatError as exc:
            raise _EndTurn(TurnStatus.ASKED_BACK, str(exc)) from None
        self._save(question=question)
        return question

    def own(self, gateway: RunsRequests, question: ChatQuestion) -> OwnCall:
        day = _day(self.turn.created_at)

        def request(fix: tuple[str, ...]) -> BrainRequest:
            return carter.own_request(question, day=day, fix=fix, **self._tags())

        def check(answer: BaseModel, given: str) -> Verdict[OwnCall]:
            assert isinstance(answer, OwnCallAnswer)  # noqa: S101 (the request's schema)
            return carter.check_own(answer, question, given, known_players=self.names)

        call, source = self._checked(gateway, request, check)
        self._save(_Said("first", question, call, source), own_call=call)
        return call

    def reply(self, gateway: RunsRequests, question: ChatQuestion, own: OwnCall | None) -> None:
        day = _day(self.turn.created_at)
        with self.transaction() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            held = takes.list_for_user(session, self.turn.user_id)
        said = [t.reply for t in self.before if t.reply is not None]
        latest = said[-1] if said else None
        theirs = carter.TheirSide(
            message=self.turn.message,
            takes=_takes(held, question, self.turn.created_at),
            earlier=tuple(
                carter.Exchange(t.message, None if t.reply is None else t.reply.answer.text)
                for t in self.talked[-EARLIER:]
            ),
            latest=latest,
        )

        def request(fix: tuple[str, ...]) -> BrainRequest:
            return carter.reply_request(question, own, theirs, day=day, fix=fix, **self._tags())

        def check(answer: BaseModel, given: str) -> Verdict[ChatReply]:
            assert isinstance(answer, ReplyAnswer)  # noqa: S101 (the request's schema)
            return carter.check_reply(
                answer, question, own, theirs, given, known_players=self.names
            )

        reply, source = self._checked(gateway, request, check)
        self._save(
            _Said("changed", question, reply, source) if reply.changed else None,
            reply=reply, status=TurnStatus.ANSWERED,
        )  # fmt: skip

    # ---------------------------------------------------------------------------- asking and saving

    def _checked[T](
        self,
        gateway: RunsRequests,
        request: Callable[[tuple[str, ...]], BrainRequest],
        check: Callable[[BaseModel, str], Verdict[T]],
    ) -> tuple[T, AiSource]:
        """An answer that passed, on the first try or the second. Both are checked against the
        first prompt: the second also quotes the first answer's mistakes, which mustn't count as
        given."""
        given = request(()).prompt
        fix: tuple[str, ...] = ()
        for _ in range(TRIES):
            verdict: Verdict[T] | None = None

            def judge(answer: BaseModel) -> dict[str, int]:
                nonlocal verdict
                verdict = check(answer, given)
                return dict(verdict.problems)

            _, source = self._once(gateway, request(fix), judge)
            assert verdict is not None  # noqa: S101 (an answer that came back was judged)
            if verdict.checked is not None:
                return verdict.checked, source
            fix = verdict.words
        raise _EndTurn(TurnStatus.FACTS_ONLY, NO_ANSWER)

    def _once(
        self,
        gateway: RunsRequests,
        request: BrainRequest,
        judge: Callable[[BaseModel], dict[str, int]] | None,
    ) -> tuple[BaseModel, AiSource]:
        """One request. Every attempt is saved the moment it ends, whatever came of it."""
        asked = hashlib.sha256(request.prompt.encode()).hexdigest()
        source: AiSource | None = None

        def save(attempt: Attempt, answer: BaseModel | None) -> None:
            nonlocal source
            self.attempts += 1
            problems = judge(answer) if judge is not None and answer is not None else None
            record = gateway_record(
                attempt, request, number=self.attempts, app_run_id=self.turn.id,
                league_id=self.league.id, purpose=AttemptPurpose.CHAT, report_kind=None,
                report_date=_day(self.turn.created_at), fact_sheet_id=None, sheet_hash=asked,
                model=self.carter.model, effort=self.carter.effort,
                rules_version=carter.RULES_VERSION, rejections=problems, now=self.clock.now(),
            )  # fmt: skip
            with self.transaction() as session:
                brain_attempts.save(session, record)
            source = AiSource(
                record.id, record.trace_id, record.setup, record.model, record.prompt_version
            )

        result = gateway.run(request, on_attempt=save)
        if result.outcome is Outcome.OVER_BUDGET:
            raise _EndTurn(TurnStatus.OVER_LIMIT, _over(self.carter.limits))
        if not result.ok or result.answer is None or source is None:
            log.warning("chat_call_ended", outcome=result.outcome.value)
            raise _EndTurn(TurnStatus.FAILED, STOPPED)
        return result.answer, source

    def _tags(self) -> dict[str, str]:
        return {"run_id": str(self.turn.id), "league": str(self.league.id)}

    def _save(self, said: _Said | None = None, **changes: object) -> None:
        """Saves the turn as it is now, with its registry row in the same transaction."""
        if changes.get("status") is not None:
            changes["answered_at"] = self.clock.now()
        after = self.turn.model_copy(update=changes)
        with self.transaction() as session:
            turns.save(session, after)
            if said is not None:
                self._log(session, after, said)
        self.turn = after

    def _log(self, session: Session, turn: ChatTurn, said: _Said) -> None:
        now, question, call = self.clock.now(), said.question, said.call
        basis = _basis(session, self.league, question, now)
        why_not = "no rules saved" if basis is None else worth_logging(question, basis, now)
        if basis is None or call.choice is None or why_not is not None:
            log.info("chat_call_not_logged", kind=question.kind.value, reason=why_not)
            return
        log_chat_call(
            session, league_id=self.league.id, topic_id=turn.topic_id, turn_id=turn.id,
            stage=said.stage, day=_day(now), question=question, choice=call.choice,
            drop=call.drop, confidence=call.confidence, basis=basis, source=said.source, now=now,
        )  # fmt: skip

    def close(self, status: TurnStatus, note: str) -> None:
        self._save(status=status, note=note)


def _still_asks(question: ChatQuestion, reading: ChatReading) -> bool:
    """Whether the question at hand covers what this message asks."""
    if not reading.kind.decides:
        return True
    adds = {ChatKind.ADD, ChatKind.WHO_TO_ADD}
    if reading.kind is not question.kind and not {reading.kind, question.kind} <= adds:
        return False
    offered = {
        normalize_name(p.name)
        for p in question.players
        if question.kind is ChatKind.TRADE or p.id in {*question.choices, *question.drops}
    }
    return {normalize_name(n) for n in (*reading.players, *reading.giving_up)} <= offered


def _question(before: list[ChatTurn]) -> ChatQuestion:
    """The subject's question as it stands: the newest one saved."""
    return next(t.question for t in reversed(before) if t.question is not None)


def _basis(
    session: Session, league: League, question: ChatQuestion, now: datetime
) -> CallBasis | None:
    rules = league_data.latest_rules(session, league.id)
    if rules is None:
        return None
    snapshot = nba.latest_projection_snapshot(
        session, Provider.ESPN, ProjectionScope.SEASON, None, now
    )
    offered = [p.player_id for p in question.players if p.id in question.choices]
    teams = {team for _, team, _ in players.profiles(session, offered).values() if team}
    today = _day(now)
    tips = [
        tip
        for _, tip, _, home, away in nba.games_between(
            session, league.season, today, today + timedelta(days=6)
        )
        if tip > now and teams & {home, away}
    ]
    return CallBasis(
        owner=CallOwner(league.user_id, league.platform, rules[1].format),
        settings_version=rules[0],
        projection_snapshot_ids=() if snapshot is None else (snapshot,),
        first_tip_utc=min(tips, default=None),
    )


def _takes(held: list[SavedTake], question: ChatQuestion, now: datetime) -> tuple[str, ...]:
    """The user's takes on these players that still hold, oldest first."""
    about = {p.player_id for p in question.players}
    return tuple(
        f"Your take on {t.player_name} from {t.take.created_at.astimezone(NBA_TIMEZONE):%B} "
        f"{_day(t.take.created_at).day}: {' '.join(t.take.text.split())}"
        for t in reversed(held)
        if t.take.player_id in about
        and t.superseded_by_id is None
        and (t.window_end is None or t.window_end > now)
    )


def _over(limits: ChatLimits) -> str:
    return (
        f"That's all the chat can spend for now: ${limits.day_usd:.2f} a day and "
        f"${limits.month_usd:.2f} a month."
    )


def _day(at: datetime) -> date:
    return at.astimezone(NBA_TIMEZONE).date()
