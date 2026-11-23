"""The daily report, engine-only until M4: one ReportDocument per league, cards written by code.

For a lock-in league: one lock-or-pass card per open decision, read from the registry entry so
the card says exactly what was logged, plus a recap. Sleeper's numbers don't show locks, so the
user taps "I locked" on a card (ADR 0034); a player locked this week gets no card and the recap
lists him. Not tapping is the pass. Every league, lock-in or not, also gets the "what happened"
cards (`reports.recap`), after any decisions.
"""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import JsonValue

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.recommendations import Action, Recommendation
from fantasy_helper.domain.reports import Card, CardKind, ReportDocument, ReportKind, bullets
from fantasy_helper.facts.lock_in import LockInSheet, StarterWeek


def lock_in_cards(
    sheet: LockInSheet, calls: Sequence[tuple[StarterWeek, Recommendation]]
) -> list[Card]:
    """One lock-or-pass card per call, then the recap; a card saying so if there is nothing."""
    cards = [_lock_card(starter, rec) for starter, rec in calls]
    decided = {starter.player_id for starter, _ in calls}
    recap = _recap(sheet, decided)
    if recap is not None:
        cards.append(recap)
    if not cards:
        cards.append(
            Card(
                id="lock-in-none",
                kind=CardKind.RECAP,
                title="No lock decisions today",
                body="None of your starters has an unlocked game with games still to come.",
            )
        )
    return cards


def lock_in_unavailable() -> Card:
    """Shown instead of the lock cards when they couldn't be built, so a missing card is never
    read as "nothing to decide"."""
    return Card(
        id="lock-in-unavailable",
        kind=CardKind.RECAP,
        title="Lock-or-pass calls weren't built today",
        body=(
            "Something went wrong building today's lock-or-pass calls, so none are shown. "
            "Check your starters yourself before their next game tips off."
        ),
    )


def daily_report(
    *,
    league_id: UUID,
    user_id: UUID,
    for_date: date,
    generated_at: datetime,
    cards: Sequence[Card],
) -> ReportDocument:
    """One league's daily report: its cards, in order (decisions first, then what happened)."""
    return ReportDocument(
        user_id=user_id,
        league_id=league_id,
        kind=ReportKind.DAILY,
        for_date=for_date,
        generated_at=generated_at,
        cards=tuple(cards),
        engine_only=True,
    )


def lock_in_report(
    sheet: LockInSheet,
    calls: Sequence[tuple[StarterWeek, Recommendation]],
    *,
    user_id: UUID,
    generated_at: datetime,
) -> ReportDocument:
    return daily_report(
        league_id=sheet.league.id,
        user_id=user_id,
        for_date=sheet.for_date,
        generated_at=generated_at,
        cards=lock_in_cards(sheet, calls),
    )


def _tip(at: str | datetime) -> str:
    moment = datetime.fromisoformat(at) if isinstance(at, str) else at
    local = moment.astimezone(NBA_TIMEZONE)
    return f"{local:%a} {local.strftime('%I:%M %p').lstrip('0')} ET"


def _lock_card(starter: StarterWeek, rec: Recommendation) -> Card:
    d: dict[str, Any] = dict(rec.detail)
    action = rec.claim.moves[0].action
    score, wait, margin = float(d["score"]), float(d["value_of_waiting"]), float(d["margin"])
    upcoming = d.get("upcoming") or []
    games = ", ".join(
        f"{_tip(g['tip_utc']).split()[0]} ~{float(g['mean']) * float(g['play_probability']):.1f}"
        for g in upcoming
    )
    title = (
        f"Lock {starter.name}: {score:.1f}"
        if action is Action.LOCK
        else f"Pass on {starter.name}'s {score:.1f}"
    )
    body = f"{starter.slot} · Decide before {_tip(rec.first_tip_utc)}."
    items = [
        f"His last game ({_day(d['latest_game_date'])}): {score:.1f} points",
        f"Waiting is worth {wait:.1f} with {len(upcoming)} game"
        f"{'s' if len(upcoming) != 1 else ''} left" + (f": {games}" if games else ""),
    ]
    if d.get("near_tie"):
        items.append("Close call: within 2 points either way")
    edge = abs(margin)
    reason = (
        f"{'Locking' if action is Action.LOCK else 'Waiting'} is ahead by {edge:.1f} points; "
        f"this call comes out ahead in {rec.confidence:.0%} of simulated weeks."
    )
    data: dict[str, JsonValue] = {k: v for k, v in d.items() if k != "prior_cv"}
    if starter.latest is not None:
        # What the app sends back when the user taps "I locked" (ADR 0034).
        data |= {"player_id": str(starter.player_id), "game_id": str(starter.latest.game_id)}
    return Card(
        id=f"lock-{starter.player_id}",
        kind=CardKind.LOCK_OR_PASS,
        title=title[:120],
        body=body[:1000],
        items=bullets(items),
        reason=reason,
        recommendation_id=rec.id,
        data=data,
    )


def _day(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%a")


LOCKS_NOTE = (
    "Sleeper doesn't show locks, so tap I locked on a card once you've locked that player and "
    "the app stops asking about him this week. Not tapping means you're still deciding."
)


def _recap(sheet: LockInSheet, decided: set[UUID]) -> Card | None:
    quiet = [s for s in sheet.starters if s.player_id not in decided]
    if not quiet and not decided:
        return None
    lines = [LOCKS_NOTE] if decided else []
    if quiet:
        lines.append(
            "Nothing to decide for these starters (no game yet this week, sat out, next game "
            "already started, no games left, or already locked):"
        )
    return Card(
        id="lock-in-recap",
        kind=CardKind.RECAP,
        title=f"Week {sheet.week}: {len(decided)} to decide",
        body=" ".join(lines)[:1000],
        items=bullets(_quiet_line(s) for s in quiet),
    )


def _quiet_line(starter: StarterWeek) -> str:
    if starter.locked is None:
        return starter.name
    return f"{starter.name}: locked at {starter.locked.points:.1f}"
