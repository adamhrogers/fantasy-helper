"""The chat with Carter (ADR 0071): its three requests, and the check of its two answers.

`read_request` sorts a message into a kind and names. `own_request` asks for Carter's own call and
holds nothing of the user's: not the message, not a take. `reply_request` adds them, with the first
call. Every sentence has to rest on what was given (`brain.grounding`); an answer that doesn't is
asked for once more with its problems, and after that isn't used.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

from fantasy_helper.brain.gateway import BrainRequest
from fantasy_helper.brain.grounding import Grounding
from fantasy_helper.brain.picks import PATTERNS
from fantasy_helper.brain.prompts import render
from fantasy_helper.domain.chat import (
    STAND_PAT,
    ChatFact,
    ChatQuestion,
    ChatReading,
    ChatReply,
    OwnCall,
    OwnCallAnswer,
    ReplyAnswer,
    SaidPart,
    Verdict,
)
from fantasy_helper.domain.picks import PickReason

SETUP, ROLE = "chat", "carter"  # brain/prompts/setups/chat.toml
RULES_VERSION = "chat-1"  # saved with every attempt: change it when a check changes
READ_TOKENS = 2_000
ANSWER_TOKENS = 6_000  # the pick's answers took about 1,000, thinking included
MOST_REASONS = 3
CHAT_TIMEOUT_SECONDS = 90.0


@dataclass(frozen=True)
class Exchange:
    """An earlier message on this subject, and what Carter said, if it got to an answer."""

    message: str
    said: str | None


@dataclass(frozen=True)
class TheirSide:
    """What only the reply may see."""

    message: str
    takes: tuple[str, ...] = ()  # one line each, about the question's players
    earlier: tuple[Exchange, ...] = ()  # oldest first
    latest: ChatReply | None = None  # Carter's last answer to them on this question

    def facts(self) -> tuple[ChatFact, ...]:
        """Their messages and takes as facts, so a sentence can point at "you told me"."""
        said = [*(e.message for e in self.earlier), self.message]
        return (
            *(ChatFact(f"U{n}", f"You said: {_line(m)}") for n, m in enumerate(said, start=1)),
            *(ChatFact(f"T{n}", take) for n, take in enumerate(self.takes, start=1)),
        )


def _line(text: str) -> str:
    return " ".join(text.split())


def _day(day: date) -> str:
    return f"{day:%A, %B} {day.day}, {day.year}"


def _problems(words: Sequence[str]) -> str:
    if not words:
        return ""
    return "\n".join(["\nYour last answer was not used. Fix this:", *(f"- {w}" for w in words)])


def _missing(question: ChatQuestion) -> str:
    return "".join(f"\nNot known: {m}." for m in question.missing) + ("\n" * bool(question.missing))


def _choices(question: ChatQuestion) -> str:
    names = {p.id: p.name for p in question.players}
    if not question.choices:
        listed = "; ".join(f"{p.id}: {p.name}" for p in question.players)
        players = f"The players: {listed}. " if listed else ""
        return f"{players}There is nothing to choose: choice and drop are null."
    lines = ["choice is one of:"]
    for choice in question.choices:
        lines.append(f"- {choice}: {'do nothing' if choice == STAND_PAT else names[choice]}")
    if question.drops:
        lines.append(
            f"Unless choice is {STAND_PAT}, drop is who goes for him, one of: "
            + "; ".join(f"{d}: {names[d]}" for d in question.drops)
            + "."
        )
    else:
        lines.append("drop is null.")
    others = [p for p in question.players if p.id not in {*question.choices, *question.drops}]
    if others:
        lines.append("Also asked about: " + "; ".join(f"{p.id}: {p.name}" for p in others) + ".")
    return "\n".join(lines)


def read_request(message: str, *, subject: str | None, run_id: str, league: str) -> BrainRequest:
    return BrainRequest(
        rendered=render(
            SETUP, ROLE, "read", subject=subject or "nothing yet", message=_line(message)
        ),
        schema=ChatReading, run_id=run_id, league=league, max_tokens=READ_TOKENS,
        timeout_seconds=CHAT_TIMEOUT_SECONDS,
    )  # fmt: skip


def own_request(
    question: ChatQuestion, *, day: date, run_id: str, league: str, fix: Sequence[str] = ()
) -> BrainRequest:
    """Takes no words of the user's at all, so the first call can't lean on them."""
    return BrainRequest(
        rendered=render(
            SETUP, ROLE, "own",
            day=_day(day), question=question.text, choices=_choices(question),
            missing=_missing(question), patterns=_patterns(),
            facts="\n".join(f"{f.id}: {f.text}" for f in question.facts),
            problems=_problems(fix),
        ),
        schema=OwnCallAnswer, run_id=run_id, league=league, max_tokens=ANSWER_TOKENS,
        timeout_seconds=CHAT_TIMEOUT_SECONDS,
    )  # fmt: skip


def reply_request(
    question: ChatQuestion,
    own: OwnCall | None,
    theirs: TheirSide,
    *,
    day: date,
    run_id: str,
    league: str,
    fix: Sequence[str] = (),
) -> BrainRequest:
    said = [(n, e.said) for n, e in enumerate(theirs.earlier, start=1) if e.said is not None]
    earlier = "".join(f"\nYou answered U{n}: {_line(words)}" for n, words in said)
    return BrainRequest(
        rendered=render(
            SETUP, ROLE, "reply",
            day=_day(day), question=question.text, choices=_choices(question),
            own_call=_own_call(own, theirs.latest),
            said="\n".join(f"{f.id}: {f.text}" for f in theirs.facts()),
            history=f"{earlier}\n" if earlier else "",
            cases="Both are needed."
            if question.kind.decides
            else "Both are null when there is nothing to weigh.",
            missing=_missing(question), patterns=_patterns(),
            facts="\n".join(f"{f.id}: {f.text}" for f in question.facts),
            problems=_problems(fix),
        ),
        schema=ReplyAnswer, run_id=run_id, league=league, max_tokens=ANSWER_TOKENS,
        timeout_seconds=CHAT_TIMEOUT_SECONDS,
    )  # fmt: skip


def _patterns() -> str:
    return "\n".join(f"{k}: {v}" for k, v in PATTERNS.items())


def _own_call(own: OwnCall | None, latest: ChatReply | None) -> str:
    if own is None:
        return "You haven't made a call on this."
    lines = [
        "Your first call, made before you read what they say:",
        f"- {_chosen(own)}",
        f"- {own.view.text}",
        *(f"- because: {r.text}" for r in own.reasons),
        f"- against it: {own.against.text}",
        f"- how sure: {own.confidence.value}",
    ]
    if latest is not None and (latest.choice, latest.drop) != (own.choice, own.drop):
        lines.append(f"Since then you changed it. Your choice as it stands: {_chosen(latest)}")
    return "\n".join(lines)


def _chosen(call: OwnCall | ChatReply) -> str:
    return f"choice: {call.choice or 'none'}{f', drop: {call.drop}' if call.drop else ''}"


def _part(ground: Grounding, reason: PickReason) -> SaidPart:
    text, facts = ground.read(reason)
    return SaidPart(text=text, facts=facts)


def _choice(
    ground: Grounding, question: ChatQuestion, choice: str | None, drop: str | None
) -> tuple[str | None, str | None]:
    """The choice, with a drop only where there is one to make."""
    if not question.choices:
        return None, None
    if choice not in question.choices:
        ground.wrong("choice", "choice must be one of the ids listed.")
        return None, None
    if not question.drops or choice == STAND_PAT:
        return choice, None
    if drop not in question.drops:
        ground.wrong("drop", "drop must be one of the ids listed.")
        return choice, None
    return choice, drop


def check_own(
    answer: OwnCallAnswer, question: ChatQuestion, given: str, *, known_players: Iterable[str]
) -> Verdict[OwnCall]:
    ground = Grounding(given, _facts(question), known_players=known_players)
    choice, drop = _choice(ground, question, answer.choice, answer.drop)
    if not answer.reasons:
        ground.wrong("no_reason", "Give at least one reason.")
    call = OwnCall(
        choice=choice,
        drop=drop,
        view=_part(ground, answer.view),
        reasons=tuple(_part(ground, r) for r in answer.reasons[:MOST_REASONS]),
        against=_part(ground, answer.against),
        confidence=answer.confidence,
    )
    found = ground.found()
    return Verdict(None if found else call, found, tuple(ground.words))


def check_reply(
    answer: ReplyAnswer,
    question: ChatQuestion,
    own: OwnCall | None,
    theirs: TheirSide,
    given: str,
    *,
    known_players: Iterable[str],
) -> Verdict[ChatReply]:
    facts = _facts(question) | {f.id: f.text for f in theirs.facts()}
    ground = Grounding(given, facts, known_players=known_players)
    choice, drop = _choice(ground, question, answer.choice, answer.drop)
    both = answer.case_for is not None and answer.case_against is not None
    if question.kind.decides and not both:
        ground.wrong("one_sided", "Give the case for and the case against.")
    stands = theirs.latest or own
    changed = stands is not None and (choice, drop) != (stands.choice, stands.drop)
    if changed and answer.changed_because is None:
        ground.wrong(
            "silent_change", "Your choice isn't the one you last made: say in changed_because why."
        )
    take = answer.take
    if take is not None and question.player(take.player) is None:
        take = None  # not about a player of this question: there is nothing to save it on
    reply = ChatReply(
        case_for=None if answer.case_for is None else _part(ground, answer.case_for),
        case_against=None if answer.case_against is None else _part(ground, answer.case_against),
        answer=_part(ground, answer.answer),
        choice=choice,
        drop=drop,
        confidence=answer.confidence,
        changed_because=_part(ground, answer.changed_because)
        if changed and answer.changed_because is not None
        else None,
        agrees=answer.agrees,
        take=take,
    )
    found = ground.found()
    return Verdict(None if found else reply, found, tuple(ground.words))


def _facts(question: ChatQuestion) -> dict[str, str]:
    return PATTERNS | {f.id: f.text for f in question.facts}
