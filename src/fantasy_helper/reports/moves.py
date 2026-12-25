"""The engine's streaming move cards, read from the registry entry so a card says exactly what
was logged: the daily report's and the weekly overview's are the same card (M4 B1).

The daily report's say "Engine plan" so they can stand beside the AI's picks once the brain is
connected (M4 B2), and the weekly overview, which may show a different engine plan that morning,
can be told apart from them.
"""

from collections.abc import Sequence
from datetime import date

from fantasy_helper.domain.facts import FactAdds
from fantasy_helper.domain.recommendations import Recommendation
from fantasy_helper.domain.reports import Card, CardKind, bullets
from fantasy_helper.domain.screens import MoveSource, ScreenMove, ScreenPlayer

ENGINE_PLAN = "Engine plan"


def adds_left(adds: FactAdds) -> str:
    """ "3 of 4 adds left this week", for a league that limits adds."""
    plural = "s" if adds.allowed != 1 else ""
    return f"{adds.left} of {adds.allowed} add{plural} left this week"


def move_card(index: int, rec: Recommendation, *, prefix: str, body: str = "") -> Card:
    d = rec.detail
    added = int(d["games_added"])  # type: ignore[arg-type]
    return Card(
        id=f"{prefix}-move-{index}",
        kind=CardKind.MOVE,
        title=f"Add {d['add_name']}, drop {d['drop_name']}"[:120],
        body=body,
        items=bullets(
            [
                f"+{float(d['gain']):.1f} expected points this week",  # type: ignore[arg-type]
                f"{added} more game{'s' if added != 1 else ''} in a starting slot",
            ]
        ),
        reason=f"Comes out ahead {rec.confidence:.0%} of the time, judging by the games' spread.",
        recommendation_id=rec.id,
        data={k: v for k, v in d.items() if k != "lineups"},  # saved for grading, not shown
    )


def daily_move_cards(calls: Sequence[Recommendation], adds: FactAdds | None) -> list[Card]:
    """One card per move of the engine's plan, in its order. Each move assumes the ones before
    it were made (`engine.streaming.plan_streams`), so the cards say so after the first."""
    cards = []
    for i, rec in enumerate(calls):
        parts = [f"{ENGINE_PLAN}, move {i + 1} of {len(calls)}" if len(calls) > 1 else ENGINE_PLAN]
        if i > 0:
            parts.append("Counts on the moves above being made first")
        if adds is not None and i == 0:
            parts.append(adds_left(adds).capitalize())
        cards.append(move_card(i, rec, prefix="daily", body=". ".join(parts) + "."))
    return cards


def engine_screen_move(rec: Recommendation) -> ScreenMove:
    """The same logged move for the main screen (ADR 0054), with its numbers on their own."""
    add, drop = rec.claim.moves[0].player_id, rec.claim.moves[1].player_id
    d = rec.detail
    return ScreenMove(
        source=MoveSource.ENGINE,
        recommendation_id=rec.id,
        add=ScreenPlayer(player_id=add, name=str(d["add_name"])),
        drop=ScreenPlayer(player_id=drop, name=str(d["drop_name"])),
        gain=round(float(d["gain"]), 1),  # type: ignore[arg-type]
        games_added=int(d["games_added"]),  # type: ignore[arg-type]
        add_days=add_days(rec),
        ahead=rec.confidence,
    )


def add_days(rec: Recommendation) -> tuple[date, ...]:
    """The days the added player starts in the lineup the call was logged with. Empty for a call
    logged without lineups."""
    lineups = rec.detail.get("lineups")
    chosen = lineups.get("engine") if isinstance(lineups, dict) else None
    days = chosen.get(str(rec.claim.moves[0].player_id)) if isinstance(chosen, dict) else None
    return tuple(date.fromisoformat(str(d)) for d in days) if isinstance(days, list) else ()
