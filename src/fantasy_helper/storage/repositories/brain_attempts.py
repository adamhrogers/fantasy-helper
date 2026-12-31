"""The attempt log's storage (ADR 0047): insert once, never update or delete (a trigger enforces
it). The caller owns the transaction; an attempt is saved in a short one of its own, right after
the attempt ends, so a later failure in the run can't lose it."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from fantasy_helper.domain.brain_attempts import (
    AttemptMatch,
    AttemptPurpose,
    AttemptResult,
    BrainAttemptRecord,
)
from fantasy_helper.domain.drafts import ReportDraft
from fantasy_helper.domain.facts import SheetKind
from fantasy_helper.storage.tables import BrainAttemptRow


def save(session: Session, attempt: BrainAttemptRecord) -> None:
    data = attempt.model_dump(mode="json")
    session.add(
        BrainAttemptRow(
            id=attempt.id, created_at=attempt.created_at, app_run_id=attempt.app_run_id,
            league_id=attempt.league_id, purpose=attempt.purpose.value,
            report_kind=None if attempt.report_kind is None else attempt.report_kind.value,
            report_date=attempt.report_date,
            fact_sheet_id=attempt.fact_sheet_id, sheet_hash=attempt.sheet_hash,
            attempt_number=attempt.attempt_number, setup=attempt.setup, model=attempt.model,
            effort=attempt.effort, prompt_version=attempt.prompt_version,
            trace_id=attempt.trace_id, request_id=attempt.request_id, outcome=attempt.outcome,
            input_tokens=attempt.input_tokens, output_tokens=attempt.output_tokens,
            cache_read_tokens=attempt.cache_read_tokens,
            cache_write_5m_tokens=attempt.cache_write_5m_tokens,
            cache_write_1h_tokens=attempt.cache_write_1h_tokens,
            cost_usd=attempt.cost_usd, cost_is_estimate=attempt.cost_is_estimate,
            draft=data["draft"], rules_version=attempt.rules_version,
            rejections=data["rejections"],
        )
    )  # fmt: skip
    session.flush()


def spent_on(
    session: Session,
    *,
    purpose: AttemptPurpose,
    report_kind: SheetKind,
    report_date: date,
    league_ids: Sequence[UUID],
) -> Decimal:
    """What every saved attempt of this purpose and kind for this report date has cost, across
    all runs: the spending limit covers reruns of the same date together (ADR 0047)."""
    if not league_ids:
        return Decimal(0)
    total = session.scalar(
        select(func.coalesce(func.sum(BrainAttemptRow.cost_usd), 0)).where(
            BrainAttemptRow.purpose == purpose.value,
            BrainAttemptRow.report_kind == report_kind.value,
            BrainAttemptRow.report_date == report_date,
            BrainAttemptRow.league_id.in_(list(league_ids)),
        )
    )
    return Decimal(total or 0)


def scheduled_spend(session: Session, report_date: date, league_ids: Sequence[UUID]) -> Decimal:
    """What the morning run has spent for this date, words and picks together: they share one limit
    (ADR 0067)."""
    return sum(
        (
            spent_on(
                session,
                purpose=purpose,
                report_kind=SheetKind.DAILY,
                report_date=report_date,
                league_ids=league_ids,
            )
            for purpose in (AttemptPurpose.REPORT, AttemptPurpose.PICK)
        ),
        Decimal(0),
    )


def chat_spend(session: Session, day: date, league_ids: Sequence[UUID]) -> tuple[Decimal, Decimal]:
    """What the chat has cost on this day, and in its calendar month so far (ADR 0071)."""
    if not league_ids:
        return Decimal(0), Decimal(0)
    cost, on = BrainAttemptRow.cost_usd, BrainAttemptRow.report_date
    today, month = session.execute(
        select(
            func.coalesce(func.sum(cost).filter(on == day), 0), func.coalesce(func.sum(cost), 0)
        ).where(
            BrainAttemptRow.purpose == AttemptPurpose.CHAT.value,
            BrainAttemptRow.league_id.in_(list(league_ids)),
            on >= day.replace(day=1),
            on <= day,
        )
    ).one()
    return Decimal(today), Decimal(month)


@dataclass(frozen=True)
class ReusableDraft:
    attempt_id: UUID
    trace_id: UUID
    draft: ReportDraft


def reusable_draft(session: Session, match: AttemptMatch) -> ReusableDraft | None:
    """The first accepted draft written for exactly these inputs, or None. Every field of
    `match` must be equal; the earliest saved attempt wins, so reruns all show the same draft."""
    row = session.scalars(
        select(BrainAttemptRow)
        .where(
            BrainAttemptRow.league_id == match.league_id,
            BrainAttemptRow.report_kind == match.report_kind.value,
            BrainAttemptRow.report_date == match.report_date,
            BrainAttemptRow.fact_sheet_id == match.fact_sheet_id,
            BrainAttemptRow.sheet_hash == match.sheet_hash,
            BrainAttemptRow.setup == match.setup,
            BrainAttemptRow.model == match.model,
            BrainAttemptRow.effort == match.effort,
            BrainAttemptRow.prompt_version == match.prompt_version,
            BrainAttemptRow.draft.is_not(None),
        )
        .order_by(BrainAttemptRow.created_at, BrainAttemptRow.id)
        .limit(1)
    ).first()
    if row is None:
        return None
    return ReusableDraft(row.id, row.trace_id, ReportDraft.model_validate(row.draft))


def run_cost(session: Session, app_run_id: UUID) -> Decimal:
    """The total cost of one app run's attempts; $0 for a run that made none."""
    total = session.scalar(
        select(func.coalesce(func.sum(BrainAttemptRow.cost_usd), 0)).where(
            BrainAttemptRow.app_run_id == app_run_id
        )
    )
    return Decimal(total or 0)


def to_domain(row: BrainAttemptRow) -> BrainAttemptRecord:
    return BrainAttemptRecord.model_validate(
        {
            "id": row.id, "created_at": row.created_at, "app_run_id": row.app_run_id,
            "league_id": row.league_id, "purpose": row.purpose, "report_kind": row.report_kind,
            "report_date": row.report_date, "fact_sheet_id": row.fact_sheet_id,
            "sheet_hash": row.sheet_hash, "attempt_number": row.attempt_number,
            "setup": row.setup, "model": row.model, "effort": row.effort,
            "prompt_version": row.prompt_version, "trace_id": row.trace_id,
            "request_id": row.request_id, "outcome": row.outcome,
            "input_tokens": row.input_tokens, "output_tokens": row.output_tokens,
            "cache_read_tokens": row.cache_read_tokens,
            "cache_write_5m_tokens": row.cache_write_5m_tokens,
            "cache_write_1h_tokens": row.cache_write_1h_tokens,
            "cost_usd": row.cost_usd, "cost_is_estimate": row.cost_is_estimate,
            "draft": row.draft, "rules_version": row.rules_version,
            "rejections": row.rejections,
        }
    )  # fmt: skip


def recent(session: Session, league_ids: Sequence[UUID], *, limit: int) -> list[BrainAttemptRecord]:
    """The newest attempts in these leagues, newest first, for `fh brain costs`."""
    if not league_ids:
        return []
    rows = session.scalars(
        select(BrainAttemptRow)
        .where(BrainAttemptRow.league_id.in_(list(league_ids)))
        .order_by(BrainAttemptRow.created_at.desc(), BrainAttemptRow.id)
        .limit(limit)
    )
    return [to_domain(r) for r in rows]


def report_results(
    session: Session, league_ids: Sequence[UUID], report_kind: SheetKind
) -> list[AttemptResult]:
    """How every scheduled report's attempts ended, oldest first (ADR 0055). Previews are left
    out, and the drafts aren't loaded."""
    if not league_ids:
        return []
    a = BrainAttemptRow
    rows = session.execute(
        select(
            a.created_at, a.app_run_id, a.league_id, a.report_date, a.setup, a.model, a.effort,
            a.prompt_version, a.rules_version, a.outcome, a.rejections,
            a.draft.is_not(None).label("accepted"),
        )
        .where(
            a.league_id.in_(list(league_ids)),
            a.purpose == AttemptPurpose.REPORT.value,
            a.report_kind == report_kind.value,
        )
        .order_by(a.created_at, a.attempt_number, a.id)
    )  # fmt: skip
    return [AttemptResult.model_validate(dict(row)) for row in rows.mappings()]


def totals_by_purpose(
    session: Session, league_ids: Sequence[UUID]
) -> dict[AttemptPurpose, Decimal]:
    """Everything ever spent in these leagues, by purpose (each purpose present, $0 if none)."""
    out = {p: Decimal(0) for p in AttemptPurpose}
    if not league_ids:
        return out
    rows = session.execute(
        select(BrainAttemptRow.purpose, func.sum(BrainAttemptRow.cost_usd))
        .where(BrainAttemptRow.league_id.in_(list(league_ids)))
        .group_by(BrainAttemptRow.purpose)
    )
    for purpose, total in rows:
        out[AttemptPurpose(purpose)] = Decimal(total)
    return out
