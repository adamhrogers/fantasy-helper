"""The daily report, engine-only until M4: one ReportDocument per league, cards written by code.

For a lock-in league: one lock-or-pass card per open decision, read from the registry entry so
the card says exactly what was logged, plus a recap. Sleeper's numbers don't show locks, so the
user taps "I locked" on a card (ADR 0034); a player locked this week gets no card and the recap
lists him. Not tapping is the pass. Then a card for the opponent's starters who have played this
week, one tap per game he might have locked, with my chance to win (ADR 0037): there, not tapping
means not known. Every league, lock-in or not, also gets the "what happened" cards
(`reports.recap`), after any decisions.
"""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import JsonValue

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import FactMatchup
from fantasy_helper.domain.recommendations import Action, Recommendation
from fantasy_helper.domain.reports import Card, CardKind, ReportDocument, ReportKind, bullets
from fantasy_helper.domain.screens import LeagueScreen
from fantasy_helper.facts.lock_in import LockInSheet, OpponentStarter, StarterWeek


def lock_in_cards(
    sheet: LockInSheet,
    calls: Sequence[tuple[StarterWeek, Recommendation]],
    forecast: FactMatchup | None = None,
    head_to_head: Card | None = None,
) -> list[Card]:
    """One lock-or-pass card per call, then the recap (a card saying so if there is nothing), then
    the head-to-head card (built by the caller, which keeps its failure away from the rest), then
    the opponent's locks with `forecast`'s chance to win."""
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
    if head_to_head is not None:
        cards.append(head_to_head)
    opponent = opponent_locks_card(sheet, forecast)
    if opponent is not None:
        cards.append(opponent)
    return cards


def opponent_locks_card(sheet: LockInSheet, forecast: FactMatchup | None) -> Card | None:
    """The opponent's starters who have played this week, each game one tap ("locked this one",
    ADR 0037), and my chance to win when it could be worked out. An untapped starter isn't
    known: the forecast counts him at the engine's estimate with its spread, or once he's done for
    the week at his last game with the spread of his games. None when no opponent is stored or
    none of his starters has played yet."""
    opp = sheet.opponent
    if opp is None:
        return None
    played = [s for s in opp.starters if s.games]
    if not played:
        return None
    starters = len(opp.starters)
    chance = forecast.win_probability if forecast is not None else None
    if chance is None:
        title = f"Week {sheet.week}: which of {opp.name}'s starters locked?"
    else:
        title = f"Week {sheet.week} vs {opp.name}: {chance:.0%} to win"
        if opp.untold:
            title += f" ({opp.untold} of {starters} starters untold)"
    body = (
        f"Tap the game each of {opp.name}'s starters locked, once you know it. A starter not "
        "tapped counts at the engine's estimate with its spread, or once he's done for the week "
        "at his last game with the spread of his games."
    )
    if chance is not None:
        body += " The chance uses taps made before this report; a tap now counts from tomorrow's."
    items: list[str] = []
    if forecast is not None:
        items.append(
            f"Projected: you {forecast.my_points:.0f} (± {forecast.my_sd:.0f}), "
            f"{opp.name} {forecast.their_points:.0f} (± {forecast.their_sd:.0f})"
        )
    items += [_opponent_line(s) for s in played]
    data: dict[str, JsonValue] = {
        "week": sheet.week,
        "opponent": opp.name,
        "untold": opp.untold,
        "starters": starters,
        # What the app sends back when the user taps a game (PUT /v1/locks, ADR 0034).
        "players": [
            {
                "player_id": str(s.player_id),
                "name": s.name,
                "slot": s.slot,
                "locked_game_id": str(s.locked.game_id) if s.locked is not None else None,
                "games": [
                    {"game_id": str(g.game_id), "day": g.game_date.isoformat(), "points": g.points}
                    for g in s.games
                ],
            }
            for s in played
        ],
    }
    if forecast is not None:
        data["matchup"] = forecast.model_dump(mode="json")
    return Card(
        id="opponent-locks",
        kind=CardKind.OPPONENT_LOCKS,
        title=title[:120],
        body=body[:1000],
        items=bullets(items),
        reason="Each starter counts one game: the one he locked, or his last if he never locks.",
        data=data,
    )


def _opponent_line(starter: OpponentStarter) -> str:
    head = f"{starter.name} ({starter.slot})"
    if starter.locked is not None:
        return f"{head}: locked {starter.locked.game_date:%a} at {starter.locked.points:.1f}"
    games = ", ".join(f"{g.game_date:%a} {g.points:.1f}" for g in starter.games)
    return f"{head}: {games}, not tapped"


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
    screen: LeagueScreen | None = None,
) -> ReportDocument:
    """One league's daily report: its cards, in order (decisions first, then what happened), and
    what its main screen draws (ADR 0053)."""
    return ReportDocument(
        user_id=user_id,
        league_id=league_id,
        kind=ReportKind.DAILY,
        for_date=for_date,
        generated_at=generated_at,
        cards=tuple(cards),
        engine_only=True,
        screen=screen,
    )


def lock_in_report(
    sheet: LockInSheet,
    calls: Sequence[tuple[StarterWeek, Recommendation]],
    *,
    user_id: UUID,
    generated_at: datetime,
    forecast: FactMatchup | None = None,
    head_to_head: Card | None = None,
) -> ReportDocument:
    return daily_report(
        league_id=sheet.league.id,
        user_id=user_id,
        for_date=sheet.for_date,
        generated_at=generated_at,
        cards=lock_in_cards(sheet, calls, forecast, head_to_head),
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
