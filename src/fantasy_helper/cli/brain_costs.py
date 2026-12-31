"""`fh brain costs`: what the model attempts have cost, read from the attempt log (ADR 0047).

Free and read-only: it makes no model call and saves nothing. It lives apart from `cli/brain.py`
and is registered under `fh brain` in `cli/main.py`."""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import typer
from sqlalchemy import text

from fantasy_helper.cli._common import fail, transaction
from fantasy_helper.config import get_settings
from fantasy_helper.domain.brain_attempts import AttemptPurpose, BrainAttemptRecord
from fantasy_helper.storage.repositories import brain_attempts, leagues, users

DEFAULT_LIMIT = 20


def _money(amount: Decimal) -> str:
    return f"${amount:.6f}"


def _tokens(value: int | None) -> str:
    return "?" if value is None else str(value)


def attempt_line(attempt: BrainAttemptRecord, league_name: str) -> str:
    """One attempt: when, what for, which setup, how it ended, and what it cost. A cost marked
    `~` is an estimate (the reply carried no usage); `draft saved` marks an accepted draft that a
    rerun with the same inputs reuses for free."""
    cost = ("~" if attempt.cost_is_estimate else "") + _money(attempt.cost_usd)
    saved = "  draft saved" if attempt.draft is not None else ""
    kind = "" if attempt.report_kind is None else f"{attempt.report_kind.value} "
    return (
        f"{attempt.created_at:%Y-%m-%d %H:%M} UTC  {attempt.purpose.value:<7}  "
        f"{kind}{attempt.report_date}  {league_name}  "
        f"#{attempt.attempt_number}  {attempt.setup} ({attempt.model}, {attempt.effort}, "
        f"prompt {attempt.prompt_version})  {attempt.outcome}  "
        f"in {_tokens(attempt.input_tokens)} / out {_tokens(attempt.output_tokens)}  "
        f"{cost}{saved}"
    )


def cost_lines(
    attempts: Sequence[BrainAttemptRecord],
    totals: Mapping[AttemptPurpose, Decimal],
    league_names: Mapping[UUID, str],
) -> list[str]:
    lines = [
        f"Newest {len(attempts)} attempt(s), newest first:" if attempts else "No attempts yet."
    ]
    lines += [
        "  " + attempt_line(a, league_names.get(a.league_id, str(a.league_id))) for a in attempts
    ]
    lines.append("")
    lines.append("Total spent, every run and preview:")
    for purpose in AttemptPurpose:
        lines.append(f"  {purpose.value:<7}  {_money(totals.get(purpose, Decimal(0)))}")
    lines.append(f"  {'all':<7}  {_money(sum(totals.values(), Decimal(0)))}")
    return lines


def costs(
    limit: Annotated[
        int, typer.Option("--limit", min=1, help="How many of the newest attempts to list.")
    ] = DEFAULT_LIMIT,
) -> None:
    """Show what each model attempt cost, the chat's included, and the totals. Free, read-only."""
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    with transaction(settings.database_url.get_secret_value()) as session:
        # Must be the transaction's first statement: Postgres then refuses any write in it.
        session.execute(text("SET TRANSACTION READ ONLY"))
        owner = users.get_owner(session)
        if owner is None:
            raise fail("no user yet: run `fh league add` first")
        owned = leagues.list_for_user(session, owner.id)
        ids = [league.id for league in owned]
        recent = brain_attempts.recent(session, ids, limit=limit)
        totals = brain_attempts.totals_by_purpose(session, ids)
    names: dict[UUID, str] = {league.id: league.name for league in owned}
    typer.echo("Model attempt costs. Read-only: no model call, nothing saved.")
    for line in cost_lines(recent, totals, names):
        typer.echo(line)
