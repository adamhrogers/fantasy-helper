"""Claude's own add of the day for the main screen, read from its registry entry, so the screen
says exactly what was logged (ADR 0064)."""

from datetime import date
from typing import Any
from uuid import UUID

from fantasy_helper.domain.recommendations import Recommendation
from fantasy_helper.domain.screens import AgentPick, PickedPlayer, PickWhy


def agent_pick(rec: Recommendation) -> AgentPick:
    d: dict[str, Any] = dict(rec.detail)
    offered = {o["player_id"]: o for o in d["offered"]}

    def player(key: str) -> PickedPlayer:
        o = offered[d[key]]
        return PickedPlayer(
            player_id=UUID(o["player_id"]),
            name=o["name"],
            projected=round(float(o["projected"]), 1),
            games=o["games"],
        )

    return AgentPick(
        recommendation_id=rec.id,
        pick=player("pick"),
        numbers=player("numbers"),
        points=d["points"],
        day=date.fromisoformat(d["day"]),
        last=date.fromisoformat(d["last"]),
        confidence=d["confidence_word"],
        reasons=tuple(PickWhy(**r) for r in d["reasons"]),
        against=PickWhy(**d["against"]),
        offered=len(offered),
        considered=d["considered"],
        **d["left_out"],
    )
