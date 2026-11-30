"""The read models agents and the app read with one lookup (ADR 0020)."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from fantasy_helper.domain.facts import DailyFactSheet, FactSheet, SheetKind
from fantasy_helper.storage.tables import FactSheetRow, LeaguePlayerValueRow

AnySheet = FactSheet | DailyFactSheet


def save_fact_sheet(session: Session, sheet: AnySheet) -> UUID:
    """Store a sheet once and return the stored row's id. The same facts again (same league,
    kind and hash) store nothing and return the row already there; the caller then updates its
    copy with `model_copy(update={"id": ...})` (ADR 0042)."""
    stmt = (
        pg_insert(FactSheetRow)
        .values(
            id=sheet.id,
            league_id=sheet.league_id,
            kind=sheet.kind.value,
            week=sheet.week,
            as_of=sheet.as_of,
            content_hash=sheet.content_hash,
            sheet=sheet.model_dump(mode="json"),
        )
        .on_conflict_do_nothing(index_elements=["league_id", "kind", "content_hash"])
        .returning(FactSheetRow.id)
    )
    stored = session.execute(stmt).scalar()
    if stored is not None:
        return stored
    return session.execute(
        select(FactSheetRow.id).where(
            FactSheetRow.league_id == sheet.league_id,
            FactSheetRow.kind == sheet.kind.value,
            FactSheetRow.content_hash == sheet.content_hash,
        )
    ).scalar_one()


def _parse(row: FactSheetRow) -> AnySheet:
    """The stored JSON minus its hash, as the class its kind names. The stored hash is the
    sheet's identity: a sheet saved before a field was added recomputes to a different hash,
    and that is never a reason to reject it."""
    data = {k: v for k, v in row.sheet.items() if k != "content_hash"}
    if row.kind == SheetKind.DAILY.value:
        return DailyFactSheet.model_validate(data)
    return FactSheet.model_validate(data)


def latest_fact_sheet(session: Session, league_id: UUID, kind: str) -> AnySheet | None:
    row = session.scalars(
        select(FactSheetRow)
        .where(FactSheetRow.league_id == league_id, FactSheetRow.kind == kind)
        .order_by(FactSheetRow.as_of.desc())
        .limit(1)
    ).first()
    return None if row is None else _parse(row)


def fact_sheet_by_id(session: Session, sheet_id: UUID) -> AnySheet | None:
    row = session.get(FactSheetRow, sheet_id)
    return None if row is None else _parse(row)


def replace_player_values(
    session: Session, league_id: UUID, rows: Sequence[dict[str, object]]
) -> int:
    session.execute(delete(LeaguePlayerValueRow).where(LeaguePlayerValueRow.league_id == league_id))
    if rows:
        session.execute(insert(LeaguePlayerValueRow), [{"league_id": league_id, **r} for r in rows])
    return len(rows)
