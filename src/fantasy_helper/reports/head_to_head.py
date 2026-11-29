"""The head-to-head card (lock-in stage 2, ADR 0037): both teams' current starters paired by
season-average rank, each with this week's lock state and the engine's estimate.

It gives no advice and no totals. The wording of every line lives here, once: `items` (bullets,
for the saved report page and any client that can't read the rows) and `data["rows"]` (the
phone's two columns) are built from the same text helpers, so the phone computes nothing.
"""

from pydantic import JsonValue

from fantasy_helper.domain.facts import (
    FactHeadToHead,
    FactHeadToHeadPlayer,
    FactPlayedGame,
    HeadToHeadStatus,
)
from fantasy_helper.domain.reports import Card, CardKind, bullets


def average_text(p: FactHeadToHeadPlayer) -> str:
    return "not enough games" if p.season_average is None else f"avg {p.season_average:.1f}"


def _count(n: int, what: str) -> str:
    return f"{n} {what}" if n == 1 else f"{n} {what}s"


def _game(day_and_points: FactPlayedGame) -> str:
    day, points = day_and_points.day, day_and_points.points
    return f"{day:%a} {points:.1f}" if day is not None else f"{points:.1f}"


def _estimate(p: FactHeadToHeadPlayer) -> str:
    return f"est. {p.expected:.1f} ± {p.sd:.1f}" if p.sd > 0 else f"est. {p.expected:.1f}"


def _left(p: FactHeadToHeadPlayer) -> str:
    """His games from today on (today's counts even if it has started: scores run through the day
    before the report). Said so that a game he is ruled out of, or that has no projection, is
    never mistaken for a normal one or for being done."""
    n, out, no_projection = p.games_left, p.games_ruled_out, p.games_without_projection
    parts = []
    if n:
        text = f"{_count(n, 'game')} from today on"
        if out == n:
            text += " (ruled out)" if n == 1 else " (all ruled out)"
        elif out:
            text += f" ({out} ruled out)"
        parts.append(text)
    if no_projection:
        if n:
            parts.append(f"{no_projection} more with no projection")
        else:
            parts.append(f"{_count(no_projection, 'game')} from today on with no projection")
    return ", ".join(parts)


def status_text(p: FactHeadToHeadPlayer) -> str:
    """His lock state this week in a few words. The opponent's untapped player is "not tapped",
    which means not known: never "not locked"."""
    if p.status is HeadToHeadStatus.LOCKED:
        if p.locked_points is None:  # cannot happen (the facts forbid it); never fail a card
            return "Locked"
        day = f" {p.locked_day:%a}" if p.locked_day is not None else ""
        return f"Locked{day} at {p.locked_points:.1f}"
    left = _left(p)
    if p.status is HeadToHeadStatus.NOT_PLAYED:
        if not left:
            return "No games before today or from today on this week"
        estimate = _estimate(p) if p.games_left > 0 else "no estimate"
        return f"No game before today, {left}, {estimate}"
    label = "Not locked" if p.status is HeadToHeadStatus.NOT_LOCKED else "Not tapped"
    games = ", ".join(_game(g) for g in p.played)
    head = f"{label} ({games})" if games else label
    if left:
        return f"{head}, {left}, {_estimate(p)}"
    return f"{head}, no games from today on, done for the week, {_estimate(p)}"


def _side(p: FactHeadToHeadPlayer | None) -> dict[str, JsonValue] | None:
    if p is None:
        return None
    return {
        "name": p.name,
        "slot": p.slot,
        "average": average_text(p),
        "status": status_text(p),
    }


def _line(rank: int, who: str, p: FactHeadToHeadPlayer | None) -> str:
    if p is None:
        return f"{rank}. {who}: no counterpart"
    return f"{rank}. {who}: {p.name} ({p.slot}), {average_text(p)}. {status_text(p)}"


def head_to_head_card(h2h: FactHeadToHead, *, daily: bool) -> Card:
    """The card for both reports. `daily` adds that a tap counts from the next report."""
    body = (
        "Each team's current starters are ranked by season average in your league's scoring and "
        "paired best against best. Estimates are the same ones the win chance uses. "
        "\"Not tapped\" means we don't know whether he locked, not that he didn't. These rows "
        "aren't advice, and they may not add up to the forecast, which picks each team's best "
        "lineup. Scores run through the day before this report, and today's game counts as still "
        "to come even if it has started."
    )
    if daily:
        body += " Taps you make now count from the next report."
    items: list[str] = []
    rows: list[JsonValue] = []
    for row in h2h.rows:
        items.append(_line(row.rank, "You", row.mine))
        items.append(_line(row.rank, h2h.opponent, row.theirs))
        rows.append({"rank": row.rank, "mine": _side(row.mine), "theirs": _side(row.theirs)})
    return Card(
        id="head-to-head",
        kind=CardKind.HEAD_TO_HEAD,
        title=f"You vs {h2h.opponent}: starters side by side"[:120],
        body=body[:1000],
        items=bullets(items),
        reason="Ranked by season average; each starter counts one game this week.",
        data={
            "opponent": h2h.opponent,
            "facts": h2h.model_dump(mode="json"),
            "rows": rows,
        },
    )
