"""The registry's storage: insert once, never update (ADR 0005)."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from fantasy_helper.domain.recommendations import Recommendation
from fantasy_helper.storage.tables import RecommendationRow


def record(session: Session, rec: Recommendation, dedupe_key: str) -> tuple[Recommendation, bool]:
    """Log a call. If the same call (same league and key) is already logged, the logged one is
    returned unchanged, with False: the registry keeps what was said first."""
    data = rec.model_dump(mode="json")
    stmt = (
        pg_insert(RecommendationRow)
        .values(
            id=rec.id,
            created_at=rec.created_at,
            league_id=rec.league_id,
            user_id=rec.user_id,
            platform=rec.platform.value,
            format=rec.format.value,
            call_type=rec.call_type.value,
            dedupe_key=dedupe_key,
            claim=data["claim"],
            baseline_call=data["baseline_call"],
            inputs=data["inputs"],
            producer=data["producer"],
            detail=data["detail"],
            expected_value=rec.expected_value,
            confidence=rec.confidence,
            outcome_window_start=rec.outcome_window.start,
            outcome_window_end=rec.outcome_window.end,
            first_tip_utc=rec.first_tip_utc,
            is_shadow=rec.is_shadow,
        )
        .on_conflict_do_nothing(index_elements=["league_id", "dedupe_key"])
        .returning(RecommendationRow.id)
    )
    if session.execute(stmt).scalar() is not None:
        return rec, True
    row = session.scalars(
        select(RecommendationRow).where(
            RecommendationRow.league_id == rec.league_id,
            RecommendationRow.dedupe_key == dedupe_key,
        )
    ).one()
    return to_domain(row), False


def to_domain(row: RecommendationRow) -> Recommendation:
    return Recommendation.model_validate(
        {
            "id": row.id, "created_at": row.created_at, "league_id": row.league_id,
            "user_id": row.user_id, "platform": row.platform, "format": row.format,
            "call_type": row.call_type, "claim": row.claim, "baseline_call": row.baseline_call,
            "inputs": row.inputs, "producer": row.producer, "detail": row.detail,
            "expected_value": row.expected_value, "confidence": row.confidence,
            "outcome_window": {"start": row.outcome_window_start, "end": row.outcome_window_end},
            "first_tip_utc": row.first_tip_utc, "is_shadow": row.is_shadow,
        }
    )  # fmt: skip


def for_league(session: Session, league_id: UUID) -> list[Recommendation]:
    rows = session.scalars(
        select(RecommendationRow)
        .where(RecommendationRow.league_id == league_id)
        .order_by(RecommendationRow.created_at)
    )
    return [to_domain(r) for r in rows]


def calls_for_grading(
    session: Session, league_ids: Sequence[UUID], *, agent_setup: str, call_types: Sequence[str]
) -> list[RecommendationRow]:
    """The saved rows (with their `dedupe_key`, which `to_domain` drops) of one producer's
    non-shadow calls of some types, for the grader. Rows come back as saved: nothing here
    validates a call, because a row that can't be read must become one "unreadable call", not
    stop the run."""
    return list(
        session.scalars(
            select(RecommendationRow)
            .where(
                RecommendationRow.league_id.in_(list(league_ids)),
                RecommendationRow.call_type.in_(list(call_types)),
                RecommendationRow.is_shadow.is_(False),
                RecommendationRow.producer["agent_setup"].astext == agent_setup,
            )
            .order_by(RecommendationRow.created_at, RecommendationRow.dedupe_key)
        )
    )


def shown_calls(
    session: Session, league_ids: Sequence[UUID], call_types: Sequence[str]
) -> list[RecommendationRow]:
    """Every producer's non-shadow calls of some types, oldest first, as saved."""
    return list(
        session.scalars(
            select(RecommendationRow)
            .where(
                RecommendationRow.league_id.in_(list(league_ids)),
                RecommendationRow.call_type.in_(list(call_types)),
                RecommendationRow.is_shadow.is_(False),
            )
            .order_by(RecommendationRow.created_at, RecommendationRow.dedupe_key)
        )
    )


def by_key(session: Session, league_id: UUID, dedupe_key: str) -> RecommendationRow | None:
    """The saved row under one league and key, or None."""
    return session.scalars(
        select(RecommendationRow).where(
            RecommendationRow.league_id == league_id,
            RecommendationRow.dedupe_key == dedupe_key,
        )
    ).one_or_none()
