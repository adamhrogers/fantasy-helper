"""The writer's draft of a daily or weekly report (M4 A2, A3).

A draft only adds words to what the engine already decided. Each item points at one engine card
or candidate move by its id (a move's id, a lock call's dedupe key, or `recap`) and explains it;
it never replaces the card, adds a move or changes a number. The report keeps showing the engine's
own cards, and a draft that names an unknown id is caught before anything shows it.

It lives in `domain` because `brain` writes it and `reports` will read it, and those two can't
import each other.

The JSON schema sent to the model carries no lengths, counts or ranges (the API would move them
into descriptions or reject them) and no recursion. Code checks the shape after parsing:
`shape_problems`.
"""

from enum import StrEnum

from fantasy_helper.domain._base import DomainModel

MAX_SUMMARY_CHARS = 600
MAX_TEXT_CHARS = 400
MAX_CHALLENGE_CHARS = 300
MAX_ITEMS = 12
MAX_CANDIDATE_ID_CHARS = 64
MAX_MOVES = 6


class Confidence(StrEnum):
    """How sure the writer is of its explanation. Words, never a number."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class DraftItem(DomainModel):
    """Words attached to one engine card or move. The card itself stays as the engine made it."""

    candidate_id: str
    text: str
    challenge: str | None = None  # the strongest reason against, if the writer sees one
    confidence: Confidence


class ReportDraft(DomainModel):
    """A summary plus one item for each card or move the writer chose to explain."""

    summary: str
    items: tuple[DraftItem, ...]
    # The engine moves the writer keeps, by id, in the order to make them (M4 A3). It may keep
    # fewer than the engine found, never others; code checks the choice and prices each step.
    # Empty by default, so a draft written before A3 still parses.
    moves: tuple[str, ...] = ()

    def shape_problems(self) -> tuple[str, ...]:
        """Everything about lengths and counts the schema leaves out, in plain words. Empty when
        the draft's shape is fine. It says nothing about whether the words are true."""
        problems: list[str] = []
        if not self.summary.strip():
            problems.append("the summary is blank")
        if len(self.summary) > MAX_SUMMARY_CHARS:
            problems.append(f"the summary is over {MAX_SUMMARY_CHARS} characters")
        if len(self.items) > MAX_ITEMS:
            problems.append(f"there are more than {MAX_ITEMS} items")
        seen: set[str] = set()
        for n, item in enumerate(self.items, start=1):
            cid = item.candidate_id
            if not cid.strip():
                problems.append(f"item {n} has no candidate id")
            elif len(cid) > MAX_CANDIDATE_ID_CHARS:
                problems.append(f"item {n}'s candidate id is over {MAX_CANDIDATE_ID_CHARS} chars")
            elif cid in seen:
                problems.append(f"item {n} repeats candidate id {cid!r}")
            seen.add(cid)
            if not item.text.strip():
                problems.append(f"item {n}'s text is blank")
            if len(item.text) > MAX_TEXT_CHARS:
                problems.append(f"item {n}'s text is over {MAX_TEXT_CHARS} characters")
            if item.challenge is not None and len(item.challenge) > MAX_CHALLENGE_CHARS:
                problems.append(f"item {n}'s challenge is over {MAX_CHALLENGE_CHARS} characters")
        if len(self.moves) > MAX_MOVES:
            problems.append(f"more than {MAX_MOVES} moves are kept")
        for mid in self.moves:
            if not mid.strip() or len(mid) > MAX_CANDIDATE_ID_CHARS:
                problems.append(f"a kept move id is blank or over {MAX_CANDIDATE_ID_CHARS} chars")
                break
        return tuple(problems)

    def unknown_candidates(self, known: frozenset[str]) -> tuple[str, ...]:
        """The ids the draft names that aren't on the sheet, in order."""
        return tuple(i.candidate_id for i in self.items if i.candidate_id not in known)
