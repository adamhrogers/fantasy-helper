"""The weekly overview: one ReportDocument per league, cards written by code from the FactSheet
(and, for moves and the matchup forecast, from what the registry logged). A card that lists
several days, players or numbers gives each its own line in `items` (bullets on the phone)."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from pydantic import JsonValue

from fantasy_helper.domain.facts import FactAdds, FactSheet, LeftOut
from fantasy_helper.domain.recommendations import CallType, Recommendation
from fantasy_helper.domain.reports import Card, CardKind, ReportDocument, ReportKind, bullets
from fantasy_helper.engine.recap import DAY_TOLERANCE
from fantasy_helper.reports.head_to_head import head_to_head_card

BELOW_REPLACEMENT_SHOWN = 3


def weekly_report(
    sheet: FactSheet,
    calls: Sequence[tuple[str, Recommendation]],
    *,
    user_id: UUID,
    generated_at: datetime,
    lock_in: bool = False,
) -> ReportDocument:
    by_type = {rec.call_type: rec for _, rec in calls}
    moves = [rec for _, rec in calls if rec.call_type is CallType.STREAM]
    cards = [c for c in (_matchup(sheet, by_type.get(CallType.MATCHUP_ODDS), lock_in),) if c]
    mismatch = _mismatch(sheet)
    if mismatch is not None:
        cards.append(mismatch)
    if sheet.head_to_head is not None:
        cards.append(head_to_head_card(sheet.head_to_head, daily=False))
    cards.append(_games(sheet, lock_in))
    lineup = _lineup(sheet)
    if lineup is not None:
        cards.append(lineup)
    cards += [_move(i, rec) for i, rec in enumerate(moves)]
    below = _below_replacement(sheet)
    if below is not None:
        cards.append(below)
    return ReportDocument(
        user_id=user_id,
        league_id=sheet.league_id,
        kind=ReportKind.WEEKLY,
        for_date=sheet.from_day,
        generated_at=generated_at,
        cards=tuple(cards),
        engine_only=True,
    )


def _span(sheet: FactSheet) -> str:
    return f"{sheet.from_day:%a %b} {sheet.from_day.day} to Sunday"


def _matchup(sheet: FactSheet, rec: Recommendation | None, lock_in: bool) -> Card | None:
    m = sheet.matchup
    if m is None:
        return None
    mine = f"you {m.my_points:.0f} (± {m.my_sd:.0f})"
    theirs = f"{m.opponent} {m.their_points:.0f} (± {m.their_sd:.0f})"
    if m.my_banked is not None and m.their_banked is not None:
        body = f"{_span(sheet)} still to play."
        items = [
            f"So far: you {m.my_banked:.0f}, {m.opponent} {m.their_banked:.0f}",
            f"Projected final: {mine}, {theirs}",
        ]
    else:
        body = f"Projected for {_span(sheet)}."
        items = [f"Projected: {mine}, {theirs}"]
    if lock_in and m.their_untold and m.their_starters:
        items.append(
            f"{m.their_untold} of {m.opponent}'s {m.their_starters} starters untold: each counts "
            "at the engine's estimate with its spread, or once he's done for the week at his last "
            "game with the spread of his games"
        )
    if m.win_probability is None:
        # A lock-in matchup always has a chance (its projection covers the whole week, ADR 0037),
        # so only a daily league lands here.
        body += (
            " The score so far isn't known here (the finished days' lineups can't be counted), "
            "so no win probability."
        )
        title = f"Week {sheet.week} vs {m.opponent}: rest of the week"
    else:
        title = f"Week {sheet.week} vs {m.opponent}: {m.win_probability:.0%} to win"
        if lock_in and m.their_untold:
            title += f" ({m.their_untold} of {m.their_starters} starters untold)"
    if lock_in:
        body += (
            " Each starter counts the game you'd lock, playing the week out optimally; a player "
            "locked counts at the score he locked. Your opponent's locks are the ones you've "
            "tapped on the daily report."
        )
    return Card(
        id="weekly-matchup",
        kind=CardKind.MATCHUP,
        title=title[:120],
        body=body[:1000],
        items=bullets(items),
        reason="A normal approximation over both teams' projected started games.",
        chart=sheet.running_totals,
        recommendation_id=rec.id if rec else None,
        data=m.model_dump(mode="json"),
    )


def _mismatch(sheet: FactSheet) -> Card | None:
    """Our points banked this week against the platform's own, only when they disagree: a match
    is the system working and says nothing (Adam, 2026-11-23)."""
    differ = [c for c in sheet.banked_checks if abs(c.ours - c.reported) > DAY_TOLERANCE]
    if not differ:
        return None
    platform = differ[0].platform
    return Card(
        id="weekly-mismatch",
        kind=CardKind.MATCHUP,
        title=f"Our points so far differ from {platform}'s"[:120],
        body=(
            f"{len(differ)} of the {len(sheet.banked_checks)} totals we compare with {platform}'s "
            "own don't agree. A saved lineup or box score is probably off, so treat the week's "
            "totals and the chart with care until it's fixed."
        ),
        items=bullets(
            f"Week {sheet.week} so far ({'you' if c.mine else c.name}): ours {c.ours:.1f}, "
            f"{c.platform} {c.reported:.1f}"
            for c in differ
        ),
        reason=(
            "Every number here is counted from box scores and the lineup each team had that "
            f"day; {platform}'s own totals for the same lineups should come out the same."
        ),
        data={
            "checks": [c.model_dump(mode="json") for c in sheet.banked_checks],
        },
    )


def _games(sheet: FactSheet, lock_in: bool) -> Card:
    items: list[str] = []
    if lock_in:
        body = (
            f"{sheet.games} games left on your active roster this week; {sheet.startable} "
            "starters have at least one game."
        )
    else:
        body = f"{sheet.startable} of your {sheet.games} games fit a starting slot."
        if not sheet.days:
            body += " No games left this week."
        items = [
            f"{d.day:%a}: {d.started} of {d.slots} slots"
            + (f", {d.games - d.started} on the bench" if d.games > d.started else "")
            for d in sheet.days
        ]
    if sheet.adds is not None:
        body += f" {adds_left(sheet.adds)}."
    data: dict[str, JsonValue] = {"games": sheet.games, "startable": sheet.startable}
    if sheet.adds is not None:
        data["adds"] = sheet.adds.model_dump(mode="json")
    return Card(
        id="weekly-games",
        kind=CardKind.RECAP,
        title=f"Week {sheet.week}: {sheet.startable} startable games",
        body=body[:1000],
        items=bullets(items),
        data=data,
    )


def adds_left(adds: FactAdds) -> str:
    """ "3 of 4 adds left this week", for a league that limits adds."""
    plural = "s" if adds.allowed != 1 else ""
    return f"{adds.left} of {adds.allowed} add{plural} left this week"


_WHY = {
    LeftOut.OUT: "not expected to play",
    LeftOut.NO_PROJECTION: "no projection for the game",
    LeftOut.OUTRANKED: "better players fill the slots",
}


def _lineup(sheet: FactSheet) -> Card | None:
    """Who had a game but wasn't counted, and why, so a count that looks wrong can be checked
    against the league's own lineup. Only shown when there's something to say."""
    left: dict[tuple[str, LeftOut, bool], list[str]] = {}
    for d in sheet.days:
        for e in d.left_out:
            left.setdefault((e.name, e.reason, e.in_lineup), []).append(f"{d.day:%a}")
    items = []
    for (name, reason, in_lineup), days in sorted(
        left.items(), key=lambda kv: (not kv[0][2], kv[0])
    ):
        where = "in your lineup, " if in_lineup and reason is not LeftOut.OUTRANKED else ""
        items.append(f"{name}: {where}{_WHY[reason]} ({', '.join(days)})")
    body = "Games the plan doesn't count, and why." if items else ""
    items += [
        f"{g.name}: no games in the schedule this week ({g.nba_team or 'no team on file'})"
        for g in sheet.without_games
    ]
    if not items:
        return None
    return Card(
        id="weekly-lineup",
        kind=CardKind.RECAP,
        title="Who the plan counted, and who it left out",
        body=body,
        items=bullets(items),
        data={
            "days": [d.model_dump(mode="json") for d in sheet.days if d.left_out],
            "without_games": [g.model_dump(mode="json") for g in sheet.without_games],
        },
    )


def _move(index: int, rec: Recommendation) -> Card:
    d = rec.detail
    added = int(d["games_added"])  # type: ignore[arg-type]
    return Card(
        id=f"weekly-move-{index}",
        kind=CardKind.MOVE,
        title=f"Add {d['add_name']}, drop {d['drop_name']}"[:120],
        body="",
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


def _below_replacement(sheet: FactSheet) -> Card | None:
    if not sheet.points_league:
        return None
    below = sorted(
        (p for p in sheet.my_players
         if p.slot != "IR" and p.value_over_replacement is not None
         and p.value_over_replacement < 0),
        key=lambda p: p.value_over_replacement or 0.0,
    )[:BELOW_REPLACEMENT_SHOWN]  # fmt: skip
    if not below:
        return None
    return Card(
        id="weekly-below-replacement",
        kind=CardKind.RECAP,
        title="Below replacement on the season",
        body="Each scores less a game than the best free agent who could fill his slot.",
        items=bullets(f"{p.name}: {p.value_over_replacement:+.1f} a game" for p in below),
    )
