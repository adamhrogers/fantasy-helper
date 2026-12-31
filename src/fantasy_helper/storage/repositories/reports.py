"""Saved reports: what the scheduled runs built, read back for the phone app and `fh report open`
(ADR 0026). One row per league, kind and date, replaced when a run repeats."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import DateTime, ScalarSelect, Select, Uuid, and_, cast, func, select, text, update
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, undefer

from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.reports import GameDay, ReportDocument, ReportKind
from fantasy_helper.domain.screens import LeagueScreen
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.storage.tables import LeagueRow, NbaGameRow, PlayerExternalIdRow, ReportRow

log = get_logger(__name__)


def save(session: Session, report: ReportDocument) -> UUID:
    """Store a report, or replace the one already saved for the same league, kind and date.
    The saved row keeps its first id (feedback will refer to it), and takes the new cards and
    screen.
    Returns that id."""
    cards = [card.model_dump(mode="json") for card in report.cards]
    screen = None if report.screen is None else report.screen.model_dump(mode="json")
    stmt = (
        pg_insert(ReportRow)
        .values(
            id=report.id,
            user_id=report.user_id,
            league_id=report.league_id,
            kind=report.kind.value,
            for_date=report.for_date,
            generated_at=report.generated_at,
            engine_only=report.engine_only,
            cards=cards,
            screen=screen,
        )
        .on_conflict_do_update(
            index_elements=["league_id", "kind", "for_date"],
            set_={
                "generated_at": report.generated_at,
                "engine_only": report.engine_only,
                "cards": cards,
                "screen": screen,
            },
        )
        .returning(ReportRow.id)
    )
    return session.execute(stmt).scalar_one()


def save_week(session: Session, report_id: UUID, week: dict[str, Any] | None) -> None:
    """Keep (or clear, on a rerun that has none) the week a daily report was worked out from. Apart
    from `save`, because Claude's words replace a report without working out its week again."""
    session.execute(update(ReportRow).where(ReportRow.id == report_id).values(saved_week=week))


def update_screen(session: Session, report_id: UUID, screen: LeagueScreen) -> None:
    """Replace only a report's screen (ADR 0074): its cards, words and time stay the morning's."""
    session.execute(
        update(ReportRow)
        .where(ReportRow.id == report_id)
        .values(screen=screen.model_dump(mode="json"))
    )


@dataclass(frozen=True)
class SavedWeek:
    league_id: UUID
    screen: LeagueScreen | None
    week: dict[str, Any] | None


def saved_week(session: Session, user_id: UUID, report_id: UUID) -> SavedWeek | None:
    """One of the user's own reports, for a recalculation. Someone else's looks the same as none."""
    row = session.scalar(
        select(ReportRow)
        .where(ReportRow.id == report_id, ReportRow.user_id == user_id)
        .options(undefer(ReportRow.saved_week))
    )
    return None if row is None else SavedWeek(row.league_id, _screen(row), row.saved_week)


def latest_date(session: Session, user_id: UUID, kind: ReportKind) -> date | None:
    return session.scalar(
        select(func.max(ReportRow.for_date)).where(
            ReportRow.user_id == user_id, ReportRow.kind == kind.value
        )
    )


def for_user(
    session: Session, user_id: UUID, kind: ReportKind, for_date: date | None = None
) -> list[ReportDocument]:
    """A user's reports of one kind for one date (default: the latest date that has any), one per
    league, by league name. One query either way: the phone app calls this on every open (the hot
    read path, ADR 0020), so the latest date is a subquery, not a first round trip."""
    rows = session.scalars(_reports(user_id, kind, for_date))
    return [to_domain(row) for row in rows]


@dataclass(frozen=True)
class PhoneReports:
    """What the phone app shows for one kind and date."""

    reports: list[ReportDocument]
    games: GameDay | None  # daily reports only; None when there are none
    espn_ids: dict[UUID, str]  # the players the reports name -> ESPN's number for them (photos)


def for_phone(
    session: Session, user_id: UUID, kind: ReportKind, for_date: date | None = None
) -> PhoneReports:
    """`for_user`'s reports with what the app draws around them. Still one query (the hot read
    path): the date's NBA schedule comes from two small subqueries on `nba_games`' indexed
    tip-off time, and the players' ESPN numbers from one on the crosswalk's indexed player."""
    columns: list[Any] = [_espn_ids().label("espn_ids")]
    if kind is ReportKind.DAILY:
        day = ReportRow.for_date
        start = func.timezone(NBA_TIMEZONE.key, cast(day, DateTime))  # midnight Eastern, as UTC
        end = func.timezone(NBA_TIMEZONE.key, cast(day, DateTime) + timedelta(days=1))
        on_day = and_(NbaGameRow.tip_utc >= start, NbaGameRow.tip_utc < end)
        columns += [
            select(func.min(NbaGameRow.tip_utc)).where(on_day).scalar_subquery().label("tip"),
            select(func.count()).select_from(NbaGameRow).where(on_day).scalar_subquery()
            .label("games"),
        ]  # fmt: skip
    rows = session.execute(_reports(user_id, kind, for_date, *columns)).all()
    games = None
    if rows and kind is ReportKind.DAILY:
        games = GameDay(day=rows[0][0].for_date, games=rows[0].games, first_tip_utc=rows[0].tip)
    return PhoneReports(
        reports=[to_domain(row[0]) for row in rows],
        games=games,
        espn_ids={UUID(pid): ext for row in rows for pid, ext in (row.espn_ids or {}).items()},
    )


# Every UUID anywhere in a report's cards and screen. They name players under several keys
# (`player_id`, `add`, `drop`), so this looks at the values; the ones that aren't players match
# nobody.
_UUIDS = 'strict $.** ? (@.type() == "string" && @ like_regex "^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")'  # noqa: E501


def _espn_ids() -> ScalarSelect[Any]:
    """{player: ESPN id} for the players one report names, or null when it names none."""
    whole = func.jsonb_build_array(ReportRow.cards, ReportRow.screen)
    found = func.jsonb_path_query(whole, cast(_UUIDS, JSONPATH)).column_valued("found")
    mentioned = select(cast(found.op("#>>")(text("'{}'")), Uuid)).correlate(ReportRow)
    return (
        select(
            func.jsonb_object_agg(PlayerExternalIdRow.player_id, PlayerExternalIdRow.external_id)
        )
        .where(PlayerExternalIdRow.source == "espn", PlayerExternalIdRow.player_id.in_(mentioned))
        .correlate(ReportRow)
        .scalar_subquery()
    )


def _reports(user_id: UUID, kind: ReportKind, for_date: date | None, *columns: Any) -> Select[Any]:
    day = (
        for_date
        if for_date is not None
        else select(func.max(ReportRow.for_date))
        .where(ReportRow.user_id == user_id, ReportRow.kind == kind.value)
        .scalar_subquery()
    )
    return (
        select(ReportRow, *columns)
        .join(LeagueRow, LeagueRow.id == ReportRow.league_id)
        .where(
            ReportRow.user_id == user_id, ReportRow.kind == kind.value, ReportRow.for_date == day
        )
        .order_by(LeagueRow.name, ReportRow.league_id)
    )


def _screen(row: ReportRow) -> LeagueScreen | None:
    """The saved screen, or None when this version of the code can't read it. The API and the jobs
    update separately, and the cards say the same things, so a screen is never worth losing the
    report over."""
    if row.screen is None:
        return None
    try:
        return LeagueScreen.model_validate(row.screen)
    except ValidationError as exc:
        log.warning("saved_screen_unreadable", report_id=str(row.id), errors=exc.error_count())
        return None


def to_domain(row: ReportRow) -> ReportDocument:
    return ReportDocument.model_validate(
        {
            "id": row.id, "user_id": row.user_id, "league_id": row.league_id,
            "kind": row.kind, "for_date": row.for_date, "generated_at": row.generated_at,
            "cards": row.cards, "engine_only": row.engine_only, "screen": _screen(row),
        }
    )  # fmt: skip


@dataclass(frozen=True)
class Announcement:
    """What a report push would announce: the reports of one kind for some dates, as saved."""

    reports: int
    cards: int
    already_sent: bool  # a push for any of them was already accepted (ADR 0030)


def announcement(
    session: Session, user_id: UUID, kind: ReportKind, dates: Collection[date]
) -> Announcement:
    """Counts for the push, read from what is committed, and whether it already went out."""
    total_cards, total_reports, sent = session.execute(
        select(
            func.coalesce(func.sum(func.jsonb_array_length(ReportRow.cards)), 0),
            func.count(ReportRow.id),
            func.count(ReportRow.notified_at),
        ).where(
            ReportRow.user_id == user_id,
            ReportRow.kind == kind.value,
            ReportRow.for_date.in_(dates),
        )
    ).one()
    return Announcement(reports=total_reports, cards=int(total_cards), already_sent=sent > 0)


def mark_notified(
    session: Session, user_id: UUID, kind: ReportKind, dates: Collection[date], at: datetime
) -> int:
    """Record that the push for these reports went out. Rows already marked keep their time."""
    result = session.execute(
        update(ReportRow)
        .where(
            ReportRow.user_id == user_id,
            ReportRow.kind == kind.value,
            ReportRow.for_date.in_(dates),
            ReportRow.notified_at.is_(None),
        )
        .values(notified_at=at)
        .returning(ReportRow.id)
    )
    return len(result.all())
