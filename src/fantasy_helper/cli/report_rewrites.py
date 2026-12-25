"""`fh report rewrites`: how often Claude's drafts for the daily report are rejected (ADR 0055).

Free and read-only. It sits under `fh report` because that is what `scripts/fh-prod.sh` lets
through to the production database, where the real reports are. Registered in `cli/main.py`."""

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Annotated
from uuid import UUID

import typer
from sqlalchemy import text

from fantasy_helper.cli._common import fail, transaction
from fantasy_helper.config import get_settings
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import SheetKind
from fantasy_helper.domain.ports import SystemClock
from fantasy_helper.evaluation.rewrites import (
    FALLBACK_LIMIT,
    REWRITE_LIMIT,
    WINDOW,
    DraftedReport,
    current_window,
    drafted_reports,
    rates,
    reason_counts,
    since_last_change,
)
from fantasy_helper.storage.repositories import brain_attempts, leagues, users

DEFAULT_WEEKS = 8


def _share(n: int, of: int) -> str:
    return f"{n} of {of} ({n / of:.0%})"


def _row(label: str, reports: Sequence[DraftedReport]) -> str:
    r = rates(reports)
    return (
        f"  {label}: rewritten {_share(r.rewritten, r.reports)}, "
        f"fell back {_share(r.fell_back, r.reports)}"
    )


def rewrite_lines(
    reports: Sequence[DraftedReport], names: Mapping[UUID, str], *, today: date, weeks: int
) -> list[str]:
    if not reports:
        return ["Claude hasn't drafted a daily report in this database yet."]
    window, version = current_window(reports), reports[-1].version
    now = rates(window)
    lines = [
        f"Now: the last {now.reports} reports (up to {WINDOW}) since the last change, on "
        f"{since_last_change(reports)[0].day}",
        f"  rewritten {_share(now.rewritten, now.reports)}, alert at {REWRITE_LIMIT}",
        f"  fell back {_share(now.fell_back, now.reports)}, alert at {FALLBACK_LIMIT}",
        f"  written by {version.model} ({version.effort}), prompt {version.prompt}, "
        f"checked by {version.rules or 'rules not recorded'}",
        "",
    ]
    this_monday = today - timedelta(days=today.weekday())
    shown = [r for r in reports if r.day >= this_monday - timedelta(weeks=weeks - 1)]
    if not shown:
        return [*lines, f"No reports in the last {weeks} week(s)."]
    by_week: dict[date, list[DraftedReport]] = {}
    by_league: dict[UUID, list[DraftedReport]] = {}
    for r in shown:
        by_week.setdefault(r.day - timedelta(days=r.day.weekday()), []).append(r)
        by_league.setdefault(r.league_id, []).append(r)
    lines.append("By week, newest first:")
    lines += [_row(f"week of {monday}", by_week[monday]) for monday in sorted(by_week)[::-1]]
    lines += ["", f"By league, last {weeks} week(s):"]
    lines += [_row(names.get(lid, str(lid)), rs) for lid, rs in by_league.items()]
    lines += ["", f"Why drafts were rejected, last {weeks} week(s), in how many reports:"]
    lines += [f"  {kind}: {n}" for kind, n in reason_counts(shown)] or ["  none recorded"]
    unknown = sum(r.rewritten and not r.reasons for r in shown)
    if unknown:
        lines.append(f"  not recorded (before reasons were saved): {unknown}")
    return lines


def rewrites(
    weeks: Annotated[
        int, typer.Option("--weeks", min=1, max=60, help="How many weeks to break down.")
    ] = DEFAULT_WEEKS,
) -> None:
    """Show how often Claude's drafts were rejected, and why. Free, read-only."""
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    with transaction(settings.database_url.get_secret_value()) as session:
        # Must be the transaction's first statement: Postgres then refuses any write in it.
        session.execute(text("SET TRANSACTION READ ONLY"))
        owner = users.get_owner(session)
        if owner is None:
            raise fail("no user yet: run `fh league add` first")
        names = {league.id: league.name for league in leagues.list_for_user(session, owner.id)}
        results = brain_attempts.report_results(session, list(names), SheetKind.DAILY)
    typer.echo(
        "How often Claude's drafts for the daily report were rejected. Read-only. Previews, reused "
        "drafts and leagues Claude was never called for aren't counted."
    )
    today = SystemClock().now().astimezone(NBA_TIMEZONE).date()
    for line in rewrite_lines(drafted_reports(results), names, today=today, weeks=weeks):
        typer.echo(line)
