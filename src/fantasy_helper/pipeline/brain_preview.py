"""What `fh brain preview` loads (M4 A3): the latest saved weekly sheet of one league, briefed with
every name the database knows, so the guardrails can catch a player who isn't on the sheet.

It reads in a read-only transaction and returns plain data, with what earlier previews of the
same report date cost and any draft one of them saved for exactly these inputs (ADR 0047). The
paid call happens after that transaction is closed. The only writes are the attempt log's: each
attempt is saved in a short transaction of its own (`save_attempt`). A preview never saves a
report, a call in the registry or a grade.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from fantasy_helper.brain.briefing import Briefing, brief
from fantasy_helper.brain.gateway import Outcome
from fantasy_helper.brain.graph import WriterAttempt
from fantasy_helper.domain.brain_attempts import AttemptMatch, AttemptPurpose, BrainAttemptRecord
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.facts import FactSheet, SheetKind
from fantasy_helper.storage.repositories import brain_attempts, leagues, players, read_models, users
from fantasy_helper.storage.repositories.brain_attempts import ReusableDraft

KIND = SheetKind.WEEKLY  # a preview drafts the weekly overview


class PreviewError(Exception):
    """Nothing to preview; the message says why, with no league data beyond ids."""


@dataclass(frozen=True)
class PreviewInput:
    league_id: UUID
    sheet_id: UUID
    as_of: datetime
    briefing: Briefing
    sheet_hash: str
    report_date: date  # the sheet's date (Eastern), which every preview of it shares


def load_preview(session: Session, league_id: UUID | None) -> PreviewInput:
    """The owner's league (`league_id`, or the only one) and its latest weekly sheet, briefed.
    Run it first in its transaction: it makes the transaction read-only."""
    # Must be the transaction's first statement: Postgres then refuses any write in it.
    session.execute(text("SET TRANSACTION READ ONLY"))
    owner = users.get_owner(session)
    if owner is None:
        raise PreviewError("no user yet: run `fh league add` first")
    owned = leagues.list_for_user(session, owner.id)
    if league_id is not None:
        owned = [league for league in owned if league.id == league_id]
        if not owned:
            raise PreviewError(f"no league {league_id} for the owner")
    if len(owned) != 1:
        ids = "".join(f"\n  {league.id}  {league.name}" for league in owned) or " (none)"
        raise PreviewError(f"{len(owned)} leagues; pass --league with one of:{ids}")
    league = owned[0]
    sheet = read_models.latest_fact_sheet(session, league.id, SheetKind.WEEKLY.value)
    if not isinstance(sheet, FactSheet):
        raise PreviewError(
            f"no saved weekly sheet for league {league.id} ({league.name}) in this database. "
            "`fh run weekly` saves one for each league it prints with a check mark; a league "
            "marked with a cross saved none, and a run that stopped saved nothing."
        )
    names = players.known_names(session)
    briefing = brief(
        sheet, player_names=names.players, team_names=names.teams, team_codes=names.codes
    )
    return PreviewInput(
        league.id,
        sheet.id,
        sheet.as_of,
        briefing,
        sheet.content_hash,
        sheet.as_of.astimezone(NBA_TIMEZONE).date(),
    )


def attempt_match(
    loaded: PreviewInput, *, setup: str, model: str, effort: str, prompt_version: str
) -> AttemptMatch:
    return AttemptMatch(
        league_id=loaded.league_id,
        report_kind=KIND,
        report_date=loaded.report_date,
        fact_sheet_id=loaded.sheet_id,
        sheet_hash=loaded.sheet_hash,
        setup=setup,
        model=model,
        effort=effort,
        prompt_version=prompt_version,
    )


@dataclass(frozen=True)
class Earlier:
    draft: ReusableDraft | None  # a draft saved for exactly these inputs, used for free
    spent: Decimal  # what every earlier preview of this league and report date cost


def earlier_previews(session: Session, match: AttemptMatch, rewrite_prompt_version: str) -> Earlier:
    """Read in the loader's read-only transaction, before anything is sent. `match` carries the
    first prompt's version; a draft accepted only after the rewrite was saved under the rewrite
    prompt's version, so that one is looked up too (the first prompt's draft wins)."""
    spent = brain_attempts.spent_on(
        session,
        purpose=AttemptPurpose.PREVIEW,
        report_kind=match.report_kind,
        report_date=match.report_date,
        league_ids=[match.league_id],
    )
    draft = brain_attempts.reusable_draft(session, match)
    if draft is None:
        rewritten = match.model_copy(update={"prompt_version": rewrite_prompt_version})
        draft = brain_attempts.reusable_draft(session, rewritten)
    return Earlier(draft, spent)


def attempt_record(
    loaded: PreviewInput,
    preview_id: UUID,
    *,
    model: str,
    effort: str,
    seen: WriterAttempt,
    now: datetime,
) -> BrainAttemptRecord:
    attempt, usage = seen.attempt, seen.attempt.usage
    return BrainAttemptRecord(
        created_at=now,
        app_run_id=preview_id,
        league_id=loaded.league_id,
        purpose=AttemptPurpose.PREVIEW,
        report_kind=KIND,
        report_date=loaded.report_date,
        fact_sheet_id=loaded.sheet_id,
        sheet_hash=loaded.sheet_hash,
        attempt_number=seen.number,
        setup=seen.request.setup,
        model=model,
        effort=effort,
        prompt_version=seen.request.prompt_version,
        trace_id=attempt.run_id,
        request_id=attempt.request_id,
        # A trace that wasn't sent throws the answer away, so the log says so too.
        outcome=(Outcome.TRACE_FAILED if attempt.trace_problem else attempt.outcome).value,
        input_tokens=usage.input_tokens if usage is not None else None,
        output_tokens=usage.output_tokens if usage is not None else None,
        cache_read_tokens=usage.cache_read_tokens if usage is not None else None,
        cache_write_5m_tokens=usage.cache_write_5m_tokens if usage is not None else None,
        cache_write_1h_tokens=usage.cache_write_1h_tokens if usage is not None else None,
        cost_usd=attempt.cost,
        cost_is_estimate=attempt.cost_is_estimate,
        draft=seen.draft,
    )


def save_attempt(session: Session, record: BrainAttemptRecord) -> None:
    brain_attempts.save(session, record)
