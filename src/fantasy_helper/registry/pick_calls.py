"""Logging Claude's own add of the day (ADR 0064): one registry row a league and morning, before
the next tip and never edited. Its baseline is the numbers' pick from the same players over the
same days, so the two can be graded on one ruler, and the row keeps every player on offer.

Every number comes from code: the expected value is the pick's projection, and the confidence is
the fixed number for Claude's word.
"""

from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy.orm import Session

from fantasy_helper.domain.brain_attempts import CONFIDENCE_VALUES
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.picks import CheckedPick, CheckedReason, PickOption, PickSheet
from fantasy_helper.domain.recommendations import (
    Action,
    CallInputs,
    CallType,
    Claim,
    Move,
    OutcomeWindow,
    Producer,
    Recommendation,
    ai_key,
)
from fantasy_helper.registry.ai_calls import AiSource, CallOwner
from fantasy_helper.registry.calls import log_call
from fantasy_helper.storage.repositories import recommendations


def pick_key(setup: str, day: date) -> str:
    """One pick a league and morning, whoever it is, so a rerun finds it and never asks again."""
    return ai_key(setup, day, "add")


def logged_pick(session: Session, league_id: UUID, setup: str, day: date) -> Recommendation | None:
    row = recommendations.by_key(session, league_id, pick_key(setup, day))
    return None if row is None else recommendations.to_domain(row)


def log_pick(
    session: Session,
    *,
    league_id: UUID,
    owner: CallOwner,
    sheet: PickSheet,
    checked: CheckedPick,
    source: AiSource,
    now: datetime,
) -> Recommendation:
    """The pick as the registry holds it. The caller checks that the next game hasn't started."""
    pick, numbers = checked.option, sheet.numbers_pick
    over = datetime.combine(sheet.last + timedelta(days=1), time(8), NBA_TIMEZONE).astimezone(UTC)
    rec = Recommendation(
        created_at=now,
        league_id=league_id,
        user_id=owner.user_id,
        platform=owner.platform,
        format=owner.format,
        call_type=CallType.ADD_DROP,
        claim=_claim(f"Add {pick.name}: Claude's own pick for the next seven days", pick),
        expected_value=round(pick.projected, 2),
        confidence=CONFIDENCE_VALUES[checked.confidence],
        baseline_call=_claim(f"The numbers' pick: add {numbers.name}", numbers),
        inputs=CallInputs(
            projection_snapshot_ids=sheet.projection_snapshot_ids,
            settings_version=sheet.settings_version,
        ),
        producer=Producer(
            agent_setup=source.setup,
            models=(source.model,),
            prompt_version=source.prompt_version,
            trace_id=str(source.trace_id),
        ),
        outcome_window=OutcomeWindow(start=sheet.first_tip_utc, end=over),
        first_tip_utc=sheet.first_tip_utc,
        detail=_detail(sheet, checked) | {"attempt_id": str(source.attempt_id)},
    )
    return log_call(session, rec, pick_key(source.setup, sheet.day), now=now)[0]


def _claim(text: str, option: PickOption) -> Claim:
    return Claim(text=text, moves=(Move(action=Action.ADD, player_id=option.player_id),))


def _detail(sheet: PickSheet, checked: CheckedPick) -> dict[str, JsonValue]:
    def reason(r: CheckedReason) -> dict[str, JsonValue]:
        return {"text": r.text, "facts": [*r.facts]}

    return {
        "day": sheet.day.isoformat(),
        "last": sheet.last.isoformat(),
        "points": sheet.points,
        "pick": str(checked.option.player_id),
        "numbers": str(sheet.numbers_pick.player_id),
        "confidence_word": checked.confidence.value,
        "reasons": [reason(r) for r in checked.reasons],
        "against": reason(checked.against),
        "loose_numbers": checked.loose_numbers,
        "offered": [
            {
                "player_id": str(o.player_id),
                "name": o.name,
                "projected": round(o.projected, 2),
                "games": o.games,
                "status": o.status,
            }
            for o in sheet.options
        ],
        "considered": sheet.considered,
        "left_out": asdict(sheet.left_out),
        "news_complete": sheet.news_complete,
    }
