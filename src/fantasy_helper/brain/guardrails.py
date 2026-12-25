"""The guardrails: a draft is checked in three stages before anyone sees it (M4 A3, ADR 0043,
ADR 0044).

1. Schema: it is a `ReportDraft` within its limits, naming only cards on the sheet. A draft that
   fails here is not read further.
2. Facts and numbers: the text holds no typed digit, percentage, number word or name. Every
   placeholder is known, and a fact about someone follows that someone's own placeholder in the
   same sentence. (A card's own facts may also stand in its own item's sentence that names nobody.)
3. Moves: the kept moves are a choice the sheet allows, each has its item, and nothing argues
   with a lock-or-pass call (those always stand, and code adds them, ADR 0043).

Only a draft with no problem is filled in. The checks are strict on purpose: a word-level claim
code can't verify ("he's been hot") still gets through, so the rules lean towards rejecting.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum

from pydantic import ValidationError

from fantasy_helper.brain.briefing import ME, Briefing, Fact, FactKind, number
from fantasy_helper.domain.drafts import Confidence, ReportDraft
from fantasy_helper.domain.facts import FactLockChoice, MoveChoiceError

RULES_VERSION = "guardrails-2"
"""Saved with every attempt (ADR 0055), so rewrite rates from before and after a rule change are
never mixed. Give it the next number whenever a change here could pass or reject a different
draft; a test fails until someone has decided."""


class ProblemKind(StrEnum):
    SHAPE = "shape"
    UNKNOWN_CANDIDATE = "unknown_candidate"
    DIGIT = "digit"
    PERCENT = "percent"
    NUMBER_WORD = "number_word"
    NAME = "name"
    PLACEHOLDER = "placeholder"
    BINDING = "binding"
    MOVE = "move"
    LOCK = "lock"
    MISSING_ITEM = "missing_item"


@dataclass(frozen=True)
class Problem:
    kind: ProblemKind
    message: str  # for the rewrite and for the person running it; never logged


class ItemKind(StrEnum):
    MOVE = "move"
    LOCK = "lock"
    RECAP = "recap"


@dataclass(frozen=True)
class FilledItem:
    candidate_id: str
    kind: ItemKind
    text: str
    challenge: str | None
    confidence: Confidence  # a word; code maps it to a number later, reports show the word


@dataclass(frozen=True)
class KeptMove:
    id: str
    add_name: str
    drop_name: str
    gain: float  # at its place in the kept order, unrounded
    games_added: int


@dataclass(frozen=True)
class CheckedDraft:
    summary: str
    items: tuple[FilledItem, ...]
    moves: tuple[KeptMove, ...]
    lock_calls: tuple[FactLockChoice, ...]  # always every engine call, whatever the draft says


@dataclass(frozen=True)
class Verdict:
    problems: tuple[Problem, ...]
    checked: CheckedDraft | None  # only when there's no problem

    @property
    def ok(self) -> bool:
        return self.checked is not None


def counts(problems: Iterable[Problem]) -> dict[str, int]:
    """Problems by kind, for logs and the CLI: counts only, never text."""
    return dict(sorted(Counter(p.kind.value for p in problems).items()))


# ----------------------------------------------------------------------------- text patterns

PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_TOKENS = re.compile(r"\{([^{}]*)\}|([.!?;\n])")

_PERCENT = re.compile(
    "[%\u2030\u066a\ufe6a\uff05]|" r"\bper\s*cents?\b|\bpercent(?:age)?s?\b|\bpct\b", re.IGNORECASE
)
_NUMBER_WORDS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
    "thirty",
    "forty",
    "fourty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
    "hundreds?",
    "thousands?",
    "millions?",
    "billions?",
    "dozens?",
    "half",
    "halves",
    "once",
    "twice",
    "thrice",
    "doubles?",
    "doubled",
    "triples?",
    "tripled",
    "couple",
    "pairs?",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
    "eleventh",
    "twelfth",
    "thirteenth",
    "fourteenth",
    "fifteenth",
    "sixteenth",
    "seventeenth",
    "eighteenth",
    "nineteenth",
    "twentieth",
]
_NUMBER_WORD = re.compile(r"\b(?:" + "|".join(_NUMBER_WORDS) + r")\b", re.IGNORECASE)

# Name parts too common to count as a name on their own.
_NOT_A_NAME = frozenset(
    [
        "jr",
        "sr",
        "ii",
        "iii",
        "iv",
        "v",
        "the",
        "and",
        "for",
        "with",
        "from",
        "team",
        "you",
        "your",
        "our",
        "his",
        "her",
        "their",
        "this",
        "that",
        "but",
        "not",
        "van",
        "von",
        "de",
        "la",
        "le",
        "del",
        "da",
        "di",
        "st",
        "mc",
    ]
)

_LOCK_ACTION = re.compile(
    r"\b(?:un)?lock(?:s|ed|ing)?\b|\bpass(?:es|ed|ing)?\b|\bwait(?:s|ed|ing)?\b"
    r"|\bhold(?:s|ing)?\b|\bheld\b|\bskip(?:s|ped|ping)?\b|\btap(?:s|ped|ping)?\b"
    r"|\bbench(?:es|ed|ing)?\b",
    re.IGNORECASE,
)
# Words that point at the engine's calls without a placeholder ("ignore the engine's calls").
_CALL_WORDS = re.compile(r"\b(?:engines?|calls?|called|picks?|picked)\b", re.IGNORECASE)
_NEGATION = re.compile(
    r"\b(?:not|no|never|dont|avoid|instead|rather|against|ignore|overrule|reconsider|unless"
    r"|wrong|mistake)\b|\b\w+n't\b",
    re.IGNORECASE,
)


def fold(text: str) -> str:
    """Accents stripped and curly apostrophes made straight, so a name can't slip through as
    'Jose' or 'José'."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return plain.replace("\u2019", "'").replace("\u2018", "'")


def _blank_placeholders(text: str) -> str:
    return PLACEHOLDER.sub(" ", text)


def _has_digit(text: str) -> bool:
    return any(unicodedata.category(c).startswith("N") for c in text)


@dataclass(frozen=True)
class _NamePatterns:
    full: re.Pattern[str] | None  # whole player and team names, any case
    parts: re.Pattern[str] | None  # capitalized parts of player names, case as typed
    codes: re.Pattern[str] | None  # team codes, all capitals


def _alternation(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(set(words), key=lambda w: (-len(w), w)))


def name_patterns(briefing: Briefing) -> _NamePatterns:
    full = {fold(n).strip() for n in (*briefing.player_names, *briefing.team_names)}
    full = {n for n in full if n}
    parts: set[str] = set()
    for name in briefing.player_names:
        for part in re.split(r"[\s\-]+", fold(name)):
            part = part.strip(".,")
            if len(part) >= 3 and part[0].isupper() and part.lower() not in _NOT_A_NAME:
                parts.add(part)
    codes = {c.strip() for c in briefing.team_codes if len(c.strip()) >= 2}

    def compile_(words: set[str], flags: int = 0) -> re.Pattern[str] | None:
        if not words:
            return None
        return re.compile(r"(?<!\w)(?:" + _alternation(words) + r")(?!\w)", flags)

    return _NamePatterns(compile_(full, re.IGNORECASE), compile_(parts), compile_(codes))


# ----------------------------------------------------------------------------- the checks


@dataclass
class _Context:
    briefing: Briefing
    names: _NamePatterns
    kept: frozenset[str]


def _text_problems(label: str, text: str, card: str | None, ctx: _Context) -> Iterator[Problem]:
    """Stage 2 for one text field. `card` is the item's card, or None for the summary."""
    b = ctx.briefing
    for m in PLACEHOLDER.finditer(text):
        key = m.group(1)
        if key in b.subjects:
            continue
        fact = b.facts.get(key)
        if fact is None:
            yield Problem(ProblemKind.PLACEHOLDER, f"{label}: {{{key}}} is not a known placeholder")
        elif fact.move is not None and fact.move not in ctx.kept:
            yield Problem(
                ProblemKind.MOVE, f"{label}: {{{key}}} is about move {fact.move}, which isn't kept"
            )
        elif fact.kind is FactKind.TOTAL_GAIN and not ctx.kept:
            yield Problem(ProblemKind.MOVE, f"{label}: {{{key}}} needs at least one kept move")

    bare = _blank_placeholders(text)
    plain = fold(bare)
    if "{" in plain or "}" in plain:
        yield Problem(ProblemKind.PLACEHOLDER, f"{label}: a brace is not part of a placeholder")
    # Before folding too: folding turns a Roman numeral such as "\u216b" into plain letters.
    if _has_digit(bare) or _has_digit(plain):
        yield Problem(ProblemKind.DIGIT, f"{label}: types a digit; use a fact's placeholder")
    if _PERCENT.search(plain):
        yield Problem(ProblemKind.PERCENT, f"{label}: types a percentage; use a placeholder")
    if word := _NUMBER_WORD.search(plain):
        yield Problem(
            ProblemKind.NUMBER_WORD,
            f"{label}: types the number word {word.group(0)!r}; reword without it",
        )
    for pattern in (ctx.names.full, ctx.names.parts, ctx.names.codes):
        if pattern is not None and (hit := pattern.search(plain)):
            yield Problem(
                ProblemKind.NAME,
                f"{label}: types the name {hit.group(0)!r}; use its placeholder instead",
            )
            break

    yield from _binding_problems(label, text, card, ctx)


def _sentences(text: str) -> Iterator[list[tuple[str, int]]]:
    """The text's sentences as (placeholder key, position) lists; positions index `text`."""
    current: list[tuple[str, int]] = []
    for m in _TOKENS.finditer(text):
        if m.group(1) is not None:
            current.append((m.group(1), m.start()))
        else:
            yield current
            current = []
    yield current


def _sentence_spans(text: str) -> Iterator[str]:
    """The text's sentences as plain strings, split outside placeholders."""
    start = 0
    for m in _TOKENS.finditer(text):
        if m.group(2) is not None:
            yield text[start : m.start()]
            start = m.end()
    yield text[start:]


SCORED = "a score"  # the subject after a score: nobody's key, so it owns no fact


def _set_apart(text: str, start: int, end: int) -> bool:
    """Whether text[start:end] has punctuation, or an end of the text, right on both sides."""
    before, after = text[:start].rstrip(), text[end:].lstrip()
    return (not before or before[-1] in ".!?;:,(\u2013\u2014") and (
        not after or after[0] in ".!?;:,)\u2013\u2014"
    )


def _binding_problems(label: str, text: str, card: str | None, ctx: _Context) -> Iterator[Problem]:
    """A fact follows its own subject in the same sentence. One exception: in card m1's own item,
    "This move gains {m1.gain}" names nobody, so the number can only be read as that card's. Once
    the sentence names someone else, before the number or after it, the rule holds there too. "You"
    may lead a move's facts too ("{me} gain {m1.gain}"): the move is the reader's own. A lock's
    facts are its player's, so there "you" may only follow.

    A score names both sides itself, so in a sentence that names anyone it only has to be cut off
    by punctuation: "{p1} scored {recap.last_night}" would read as the player's."""
    b = ctx.briefing
    for sentence in _sentences(text):
        named = {key for key, _pos in sentence if key in b.subjects} - {ME}
        subject: str | None = None
        named_any = any(key in b.subjects for key, _pos in sentence)
        for key, pos in sentence:
            if key in b.subjects:
                subject = key
                continue
            fact: Fact | None = b.facts.get(key)
            if fact is not None and fact.kind is FactKind.SCORE:
                if named_any and not _set_apart(text, pos, pos + len(key) + 2):
                    yield Problem(
                        ProblemKind.BINDING,
                        f"{label}: {{{key}}} already says whose points they are; give it a "
                        'sentence of its own, such as "Last night: ..."',
                    )
                subject = SCORED  # it named both sides, so a later fact needs its subject again
                continue
            if fact is None or not fact.owners or subject in fact.owners:
                continue
            own_card = card is not None and key.split(".")[0] == card
            leads = subject is None or (subject == ME and fact.move is not None)
            if own_card and leads and named <= fact.owners:
                continue
            owners = " or ".join("{" + o + "}" for o in sorted(fact.owners))
            yield Problem(
                ProblemKind.BINDING,
                f"{label}: {{{key}}} must come after {owners} in the same sentence, with no "
                "other subject between",
            )


def _lock_problems(label: str, text: str, ctx: _Context) -> Iterator[Problem]:
    """A lock-or-pass call always stands. On a sheet with calls, no sentence anywhere may use a
    call's words (strict on purpose: a summary saying "skip them all" hides the calls as surely as
    an item does); no sentence with a call, or about the engine's calls, may hold a negation or a
    word of dissent, before or after the call; and a lock item takes no challenge."""
    lock_ids = {lock.id for lock in ctx.briefing.locks}
    if not lock_ids:
        return
    if label.endswith("challenge") and label.split()[1] in lock_ids:
        yield Problem(
            ProblemKind.LOCK,
            f"{label}: a lock-or-pass call takes no challenge; it stands as made, so set "
            "`challenge` to null",
        )
        return
    for sentence in _sentence_spans(text):
        keys = [m.group(1) for m in PLACEHOLDER.finditer(sentence)]
        calls = [k for k in keys if k.endswith(".call") and k.split(".")[0] in lock_ids]
        plain = fold(_blank_placeholders(sentence))
        if hit := _LOCK_ACTION.search(plain):
            yield Problem(
                ProblemKind.LOCK,
                f"{label}: says {hit.group(0)!r} about a lock-or-pass call; the call is added by "
                "code and stands as made, so describe it only through its placeholders",
            )
        neg = _NEGATION.search(plain)
        if neg and calls:
            yield Problem(
                ProblemKind.LOCK,
                f"{label}: {neg.group(0)!r} in a sentence with {{{calls[0]}}} argues with a "
                "lock-or-pass call, which stands as made",
            )
        elif neg and (about := _CALL_WORDS.search(plain)):
            yield Problem(
                ProblemKind.LOCK,
                f"{label}: {neg.group(0)!r} with {about.group(0)!r} argues with the engine's "
                "calls, which stand as made",
            )


def _shape(answer: object, briefing: Briefing) -> tuple[ReportDraft | None, list[Problem]]:
    try:
        draft = answer if isinstance(answer, ReportDraft) else ReportDraft.model_validate(answer)
    except ValidationError as exc:
        problem = Problem(ProblemKind.SHAPE, f"not a report draft ({exc.error_count()} errors)")
        return None, [problem]
    problems = [Problem(ProblemKind.SHAPE, p) for p in draft.shape_problems()]
    problems += [
        Problem(ProblemKind.UNKNOWN_CANDIDATE, f"card {cid!r} isn't on the sheet")
        for cid in draft.unknown_candidates(briefing.candidates())
    ]
    seen: set[str] = set()
    for item in draft.items:
        if item.candidate_id in seen:
            problems.append(Problem(ProblemKind.SHAPE, f"card {item.candidate_id!r} has two items"))
        seen.add(item.candidate_id)
    if len(set(draft.moves)) != len(draft.moves):
        problems.append(Problem(ProblemKind.SHAPE, "a move is kept twice"))
    return draft, problems


def _fields(draft: ReportDraft) -> Iterator[tuple[str, str, str | None]]:
    """(label, text, the item's card or None) for every text field."""
    yield "summary", draft.summary, None
    for item in draft.items:
        yield f"item {item.candidate_id} text", item.text, item.candidate_id
        if item.challenge is not None:
            yield f"item {item.candidate_id} challenge", item.challenge, item.candidate_id


def check(answer: object, briefing: Briefing) -> Verdict:
    """All three stages. Stage 1 stops the check; stages 2 and 3 both run, so one rewrite can
    fix everything at once."""
    draft, problems = _shape(answer, briefing)
    if draft is None or problems:
        return Verdict(tuple(problems), None)

    kept = tuple(draft.moves)
    gains: tuple[float, ...] = ()
    try:
        gains = briefing.step_gains(kept)
    except MoveChoiceError as exc:
        problems.append(Problem(ProblemKind.MOVE, f"the kept moves can't be made: {exc}"))

    ctx = _Context(
        briefing=briefing,
        names=name_patterns(briefing),
        kept=frozenset(kept),
    )
    for label, text, card in _fields(draft):
        problems += _text_problems(label, text, card, ctx)
        problems += _lock_problems(label, text, ctx)

    move_ids = {m.id for m in briefing.moves}
    with_items = {item.candidate_id for item in draft.items}
    for item in draft.items:
        if item.candidate_id in move_ids and item.candidate_id not in ctx.kept:
            problems.append(
                Problem(
                    ProblemKind.MOVE,
                    f"item {item.candidate_id} is about a move that isn't kept; keep it in "
                    "`moves` or drop the item",
                )
            )
    for mid in kept:
        if mid not in with_items:
            problems.append(Problem(ProblemKind.MISSING_ITEM, f"kept move {mid} has no item"))

    if problems:
        return Verdict(tuple(problems), None)
    return Verdict((), _fill(draft, briefing, dict(zip(kept, gains, strict=True))))


# ----------------------------------------------------------------------------- filling in

_YOU_AT_START = re.compile(r"(^|[.!?]\s+)you\b")


def fill(text: str, briefing: Briefing, gains: dict[str, float]) -> str:
    """Every placeholder replaced by its value, from this briefing only. Call it on checked
    text: an unknown placeholder raises `KeyError`."""

    def value(m: re.Match[str]) -> str:
        key = m.group(1)
        if (subject := briefing.subjects.get(key)) is not None:
            return subject.name
        fact = briefing.facts[key]
        if fact.kind is FactKind.STEP_GAIN:
            assert fact.move is not None  # noqa: S101 (a step gain always names its move)
            return number(gains[fact.move])
        if fact.kind is FactKind.TOTAL_GAIN:
            return number(sum(gains.values()))
        assert fact.value is not None  # noqa: S101 (a plain fact always has a value)
        return fact.value

    filled = PLACEHOLDER.sub(value, text)
    if ME in briefing.subjects:
        filled = _YOU_AT_START.sub(lambda m: m.group(1) + "You", filled)
    return filled


def _fill(draft: ReportDraft, briefing: Briefing, gains: dict[str, float]) -> CheckedDraft:
    cards = {m.id: m for m in briefing.moves}
    lock_ids = {lock.id for lock in briefing.locks}

    def kind(cid: str) -> ItemKind:
        if cid in cards:
            return ItemKind.MOVE
        return ItemKind.LOCK if cid in lock_ids else ItemKind.RECAP

    items = tuple(
        FilledItem(
            candidate_id=item.candidate_id,
            kind=kind(item.candidate_id),
            text=fill(item.text, briefing, gains),
            challenge=None if item.challenge is None else fill(item.challenge, briefing, gains),
            confidence=item.confidence,
        )
        for item in draft.items
    )
    moves = tuple(
        KeptMove(mid, cards[mid].add_name, cards[mid].drop_name, gain, cards[mid].games_added)
        for mid, gain in gains.items()
    )
    return CheckedDraft(
        summary=fill(draft.summary, briefing, gains),
        items=items,
        moves=moves,
        lock_calls=tuple(lock.choice for lock in briefing.locks),
    )
