"""The rest of season cards and the main screen's part, read from the registry entries so both say
exactly what was logged (ADR 0061)."""

from collections.abc import Sequence
from typing import Any

from fantasy_helper.domain.recommendations import Recommendation
from fantasy_helper.domain.reports import Card, CardKind, bullets
from fantasy_helper.domain.screens import ScreenPlayer, SeasonMove, SeasonView
from fantasy_helper.facts.season import SeasonSheet


def season_view(sheet: SeasonSheet, calls: Sequence[Recommendation]) -> SeasonView:
    return SeasonView(
        moves=tuple(_move(rec) for rec in calls),
        judged=len(sheet.free_agents),
        hurt=sheet.left_out.hurt,
        few_games=sheet.left_out.few_games,
        idle=sheet.left_out.idle,
        unmatched=sheet.left_out.unmatched,
    )


def _move(rec: Recommendation) -> SeasonMove:
    d: dict[str, Any] = dict(rec.detail)
    points = bool(d["points"])

    def number(key: str) -> float | None:
        return round(float(d[key]), 1) if points else None

    return SeasonMove(
        recommendation_id=rec.id,
        add=ScreenPlayer(player_id=rec.claim.moves[0].player_id, name=d["add_name"]),
        drop=ScreenPlayer(player_id=rec.claim.moves[1].player_id, name=d["drop_name"]),
        gain=round(float(d["gain"]), 1),
        ahead=rec.confidence,
        add_value=number("add_value"),
        drop_value=number("drop_value"),
        add_average=number("add_average"),
        drop_average=number("drop_average"),
        add_last=tuple(d["add_last"]) if points else (),
        helps=tuple(d["helps"]),
        costs=tuple(d["costs"]),
    )


def left_out_line(view: SeasonView) -> str:
    """Who wasn't judged, and why: "Compared 214 free agents who have played this season. Left
    out: 31 listed out, ..."."""
    left = [
        (view.hurt, "listed out"),
        (view.few_games, "with too few games"),
        (view.idle, "who haven't played lately"),
        (view.unmatched, "we couldn't match to this league's site"),
    ]
    parts = [f"{n} {why}" for n, why in left if n]
    who = "agent who has" if view.judged == 1 else "agents who have"
    line = f"Compared {view.judged} free {who} played this season."
    return f"{line} Left out: {', '.join(parts)}." if parts else line


def season_cards(view: SeasonView) -> list[Card]:
    """One card a move. The first says how many free agents were compared."""
    return [
        Card(
            id=f"season-move-{i}",
            kind=CardKind.SEASON_MOVE,
            title=f"Rest of season: add {m.add.name}, drop {m.drop.name}"[:120],
            body=left_out_line(view) if i == 0 else "",
            items=bullets(_facts(m)),
            reason=_how_sure(m),
            recommendation_id=m.recommendation_id,
        )
        for i, m in enumerate(view.moves)
    ]


def _how_sure(m: SeasonMove) -> str:
    if m.add_value is None:
        return "This way of picking hasn't been tested on past seasons for categories."
    return f"The better player from here on about {m.ahead:.0%} of the time."


def _facts(m: SeasonMove) -> list[str]:
    if m.add_value is None or m.drop_value is None:
        return [
            f"Helps {', '.join(m.helps)}" if m.helps else "A little better all round",
            f"Costs {', '.join(m.costs)}" if m.costs else "",
        ]
    last = ", ".join(f"{g:.0f}" for g in m.add_last)
    return [
        f"About +{m.gain:.1f} points a game",
        f"{m.add.name}: worth {m.add_value:.1f} a game from here on, averaging {m.add_average:.1f}",
        f"{m.drop.name}: worth {m.drop_value:.1f}, averaging {m.drop_average:.1f}",
        f"{m.add.name}'s last {len(m.add_last)} games: {last}" if m.add_last else "",
    ]
