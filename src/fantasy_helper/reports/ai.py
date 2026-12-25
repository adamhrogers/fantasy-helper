"""The daily report with the AI's words (M4 B2, ADR 0052): the engine's report, plus a summary,
the AI's picks in place of the engine's move cards, and its words on the lock and recap cards.

It takes only checked words, already filled by code, and the calls as the registry holds them, so
every number on a pick is the logged one. Lock-or-pass cards and the recap stay exactly as the
engine made them, with at most a sentence added. When the AI leaves out moves of the engine's plan,
one "Engine plan" card lists them, so a disagreement is never hidden.

The main screen (ADR 0054) gets the same words, each on its own: why, the case against and the
confidence of every pick, a sentence per lock call, the summary and the recap.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from uuid import UUID

from pydantic import JsonValue

from fantasy_helper.domain.drafts import Confidence
from fantasy_helper.domain.facts import FactAdds
from fantasy_helper.domain.recommendations import Recommendation
from fantasy_helper.domain.reports import Card, CardKind, ReportDocument, bullets
from fantasy_helper.domain.screens import (
    LeagueScreen,
    LockBoard,
    MoveSource,
    ScreenMove,
    ScreenPlayer,
)
from fantasy_helper.reports.moves import ENGINE_PLAN, add_days, adds_left

AI_PICK = "AI pick"
MAX_BODY = 1000
_NOT_RECAP = frozenset({"lock-in-recap", "lock-in-none", "lock-in-unavailable"})


@dataclass(frozen=True)
class AiPick:
    """One move the AI kept, in its order."""

    call: Recommendation  # as logged: its own values, even when a rerun drafted new words
    add_name: str
    drop_name: str
    gain: float  # what this draft's words say; the logged gain is `call.expected_value`
    games_added: int
    text: str
    challenge: str | None
    confidence: Confidence


@dataclass(frozen=True)
class AiWords:
    """An accepted draft, as the report shows it."""

    summary: str
    picks: tuple[AiPick, ...] = ()
    recap: str | None = None
    locks: Mapping[UUID, str] = field(default_factory=dict)  # by player


def _clip(text: str, limit: int = MAX_BODY) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def ai_report(engine: ReportDocument, words: AiWords, adds: FactAdds | None) -> ReportDocument:
    """The engine's report with the AI's words, under the same id. The engine's cards that aren't
    moves keep their order."""
    moves = [c for c in engine.cards if c.kind is CardKind.MOVE]
    rest = [_with_lock_words(c, words) for c in engine.cards if c.kind is not CardKind.MOVE]
    cards = [Card(id="ai-summary", kind=CardKind.RECAP, title="Claude's take",
                  body=_clip(words.summary))]  # fmt: skip
    cards += [_pick_card(i, words.picks, adds) for i in range(len(words.picks))]
    left_out = _left_out(moves, words.picks)
    if left_out is not None:
        cards.append(left_out)
    if words.recap is not None:
        at = next((i for i, c in enumerate(rest) if _is_last_night(c)), len(rest))
        rest.insert(
            at,
            Card(id="ai-recap", kind=CardKind.RECAP, title="Claude on last night",
                 body=_clip(words.recap)),
        )  # fmt: skip
    return ReportDocument.model_validate(
        engine.model_dump()
        | {
            "cards": (*cards, *rest),
            "engine_only": False,
            "screen": None if engine.screen is None else _screen(engine.screen, words),
        }
    )


def _screen(screen: LeagueScreen, words: AiWords) -> LeagueScreen:
    kept = {(p.call.claim.moves[0].player_id, p.call.claim.moves[1].player_id)
            for p in words.picks}  # fmt: skip
    left_out = [m for m in screen.moves if (m.add.player_id, m.drop.player_id) not in kept]
    return screen.model_copy(
        update={
            "moves": (*(_screen_move(p) for p in words.picks), *left_out),
            "locks": None if screen.locks is None else _locks(screen.locks, words),
            "summary": words.summary,
            "recap": words.recap,
        }
    )


def _screen_move(pick: AiPick) -> ScreenMove:
    call = pick.call
    games, gain, confidence = _logged(pick)
    return ScreenMove(
        source=MoveSource.CLAUDE,
        recommendation_id=call.id,
        add=ScreenPlayer(player_id=call.claim.moves[0].player_id, name=pick.add_name),
        drop=ScreenPlayer(player_id=call.claim.moves[1].player_id, name=pick.drop_name),
        gain=round(gain, 1),
        games_added=games,
        add_days=add_days(call),
        why=pick.text,
        against=pick.challenge,
        confidence=confidence,
    )


def _locks(board: LockBoard, words: AiWords) -> LockBoard:
    return board.model_copy(
        update={
            "mine": tuple(
                s
                if s.advice is None or s.player_id not in words.locks
                else s.model_copy(
                    update={
                        "advice": s.advice.model_copy(update={"claude": words.locks[s.player_id]})
                    }
                )
                for s in board.mine
            )
        }
    )


def _is_last_night(card: Card) -> bool:
    """The first of the "what happened" cards, which follow any lock-in cards."""
    return card.kind in (CardKind.RECAP, CardKind.MATCHUP) and card.id not in _NOT_RECAP


def _with_lock_words(card: Card, words: AiWords) -> Card:
    if card.kind is not CardKind.LOCK_OR_PASS:
        return card
    text = next((t for pid, t in words.locks.items() if card.id == f"lock-{pid}"), None)
    if text is None:
        return card
    return card.model_copy(update={"body": _clip(f"{card.body} Claude: {text}")})


def _pick_card(index: int, picks: Sequence[AiPick], adds: FactAdds | None) -> Card:
    pick, call = picks[index], picks[index].call
    head = [f"{AI_PICK}, move {index + 1} of {len(picks)}" if len(picks) > 1 else AI_PICK]
    if index > 0:
        head.append("Counts on the moves above being made first")
    if adds is not None and index == 0:
        head.append(adds_left(adds).capitalize())
    games, gain, confidence = _logged(pick)
    items = [
        f"+{gain:.1f} expected points this week",
        f"{games} more game{'s' if games != 1 else ''} in a starting slot",
    ]
    if f"{gain:.1f}" != f"{pick.gain:.1f}":
        items.append("Logged earlier today, and graded on the numbers here")
    reason = f"Confidence: {confidence}."
    if pick.challenge is not None:
        reason = f"The case against: {pick.challenge} {reason}"
    data: dict[str, JsonValue] = {
        "source": "ai",
        "add": str(call.claim.moves[0].player_id),
        "add_name": pick.add_name,
        "drop": str(call.claim.moves[1].player_id),
        "drop_name": pick.drop_name,
        "gain": round(gain, 1),
        "games_added": games,
        "confidence": confidence,
    }
    return Card(
        id=f"ai-move-{index}",
        kind=CardKind.MOVE,
        title=f"Add {pick.add_name}, drop {pick.drop_name}"[:120],
        body=_clip(". ".join(head) + ". " + pick.text),
        items=bullets(items),
        reason=reason,
        recommendation_id=call.id,
        data=data,
    )


def _logged(pick: AiPick) -> tuple[int, float, str]:
    """The games, gain and confidence word of the logged row, which a rerun never changes."""
    detail = pick.call.detail
    move, word = detail.get("move"), detail.get("confidence_word")
    games = move.get("games_added") if isinstance(move, dict) else None
    return (
        games if isinstance(games, int) else pick.games_added,
        pick.call.expected_value,
        word if isinstance(word, str) else pick.confidence.value,
    )


def _left_out(moves: Sequence[Card], picks: Sequence[AiPick]) -> Card | None:
    """The engine's planned moves the AI didn't keep, on one card; None when it kept them all."""
    kept = {(str(p.call.claim.moves[0].player_id), str(p.call.claim.moves[1].player_id))
            for p in picks}  # fmt: skip
    others = [c for c in moves if (c.data.get("add"), c.data.get("drop")) not in kept]
    if not others:
        return None
    one = len(others) == 1
    title = (
        ("The engine also had one more move" if one else f"The engine had {len(others)} more moves")
        if picks
        else ("The engine's move, not picked" if one else "The engine's moves, not picked")
    )
    return Card(
        id="engine-plan",
        kind=CardKind.MOVE,
        title=title,
        body=f"{ENGINE_PLAN}. Each gain counts on the engine's earlier moves being made first.",
        items=bullets(f"{c.title}: {c.items[0]}" if c.items else c.title for c in others),
        recommendation_id=others[0].recommendation_id if one else None,
        data={"source": "engine"},
    )
