"""Claude's own add of the day (ADR 0067): the question, and the check of the answer.

The check is short on purpose: the pick is one of the players offered, every reason rests on facts
that exist, every number in it is in the facts, and it names no player they don't. In the paid
tests 0 of 84 answers broke the first three. An answer that breaks one isn't used, and there is no
rewrite: the numbers' pick is always there. What no check can see is a claim in words alone, so the
app shows each reason with the facts it points at.
"""

from collections.abc import Iterable
from datetime import date

from fantasy_helper.brain.gateway import BrainRequest
from fantasy_helper.brain.grounding import Grounding
from fantasy_helper.brain.prompts import RenderedPrompt, render
from fantasy_helper.domain.picks import (
    CheckedPick,
    CheckedReason,
    PickAnswer,
    PickSheet,
    PickVerdict,
)

SETUP, ROLE, STEP = "pick", "picker", "add"  # brain/prompts/setups/pick.toml
# Saved with every attempt: change it when `check` changes, or how the projections are counted.
RULES_VERSION = "pick-2"
MAX_OUTPUT_TOKENS = 10_000  # as in the paid tests, where answers took about 1,000
MOST_REASONS = 3

# Found by the lab on past seasons' box scores, and worded as the paid tests sent them.
PATTERNS = {
    "L1": "When a teammate who plays 28+ minutes has been out for the team's last 5 games, a "
    "player scores 0.6 points a game more over his next 10 than his averages say.",
    "L2": "A player who starts 3 straight after starting under 30% of games before scores 1.3 "
    "points a game more over his next 10 than his averages say.",
    "L3": "After a first huge game while a regular was out, how often a bench or rotation player "
    "finished the season at top 100 level depends on how far short of it his average already "
    "was: within 2 points a game 70%, 2 to 5 short 33%, 5 to 8 short 18%, further 11%.",
    "L4": "A player who sat one night of each of his last two back to backs misses a game in the "
    "next one 62% of the time. One who sat in neither does 12% of the time.",
}
CATEGORY_SCORING = (
    " This is a categories league: a game's category score adds up the league's categories, each "
    "measured against how much it varies from game to game, with turnovers counting against."
)
MISSING_NEWS = (
    "News: some players' newest notes weren't fetched this morning, so something recent may be "
    "missing."
)


def _day(day: date) -> str:
    return f"{day:%A, %B} {day.day}, {day.year}"


def pick_prompt(sheet: PickSheet) -> RenderedPrompt:
    lines = [] if sheet.news_complete else [MISSING_NEWS, ""]
    for option in sheet.options:
        lines += [f"## {option.id}: {option.name}", *(f"{f.id}: {f.text}" for f in option.facts)]
        lines.append("")
    return render(
        SETUP, ROLE, STEP,
        day=_day(sheet.day), last=_day(sheet.last),
        unit="fantasy points" if sheet.points else "category score",
        scoring="" if sheet.points else CATEGORY_SCORING,
        patterns="\n".join(f"{k}: {v}" for k, v in PATTERNS.items()),
        facts="\n".join(lines).strip(),
    )  # fmt: skip


def pick_request(sheet: PickSheet, run_id: str, league: str) -> BrainRequest:
    """`league` is an internal id, never a name."""
    return BrainRequest(
        rendered=pick_prompt(sheet), schema=PickAnswer, run_id=run_id, league=league,
        max_tokens=MAX_OUTPUT_TOKENS,
    )  # fmt: skip


def check(answer: PickAnswer, sheet: PickSheet, *, known_players: Iterable[str]) -> PickVerdict:
    """`known_players`: every player's name the database has, to catch one the facts don't name."""
    facts = PATTERNS | {f.id: f.text for f in sheet.facts()}
    ground = Grounding(pick_prompt(sheet).text, facts, known_players=known_players)
    option = next((o for o in sheet.options if o.id == answer.pick), None)
    if option is None:
        ground.wrong("unknown_player", "That id isn't on offer.")
    if not answer.reasons:
        ground.wrong("no_reason", "There is no reason.")
    reasons = tuple(CheckedReason(*ground.read(r)) for r in answer.reasons[:MOST_REASONS])
    against = CheckedReason(*ground.read(answer.against))
    found = ground.found()
    if option is None or found:
        return PickVerdict(None, found)
    return PickVerdict(CheckedPick(option, reasons, against, answer.confidence, ground.loose), {})
