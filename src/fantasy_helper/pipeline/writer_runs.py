"""What every run of the writer shares, whether a preview by hand or the scheduled daily report:
the saved sheet it drafts from, the attempt log's rows, and a draft saved earlier for exactly the
same inputs (ADR 0047). `pipeline.brain_preview` and `pipeline.brain_report` both use it, so a
preview and a report can never disagree on what counts as the same inputs.
"""

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from fantasy_helper.brain.briefing import Briefing, brief
from fantasy_helper.brain.draft import first_request, rewrite_request
from fantasy_helper.brain.gateway import Attempt, BrainRequest, Outcome
from fantasy_helper.brain.graph import WriterAttempt
from fantasy_helper.brain.guardrails import RULES_VERSION
from fantasy_helper.domain.brain_attempts import AttemptMatch, AttemptPurpose, BrainAttemptRecord
from fantasy_helper.domain.calendar import NBA_TIMEZONE
from fantasy_helper.domain.drafts import ReportDraft
from fantasy_helper.domain.facts import DailyFactSheet, FactSheet, SheetKind
from fantasy_helper.storage.repositories import brain_attempts
from fantasy_helper.storage.repositories.brain_attempts import ReusableDraft
from fantasy_helper.storage.repositories.players import KnownNames


@dataclass(frozen=True)
class WriterInput:
    league_id: UUID
    kind: SheetKind
    sheet_id: UUID
    as_of: datetime
    briefing: Briefing
    sheet_hash: str
    report_date: date  # the report's date (Eastern), which every rerun of it shares


def writer_input(sheet: FactSheet | DailyFactSheet, names: KnownNames) -> WriterInput:
    """A saved sheet, briefed with every name the database knows, so the guardrails can catch a
    player who isn't on it."""
    return WriterInput(
        league_id=sheet.league_id,
        kind=sheet.kind,
        sheet_id=sheet.id,
        as_of=sheet.as_of,
        briefing=brief(
            sheet, player_names=names.players, team_names=names.teams, team_codes=names.codes
        ),
        sheet_hash=sheet.content_hash,
        report_date=sheet.for_date
        if isinstance(sheet, DailyFactSheet)
        else sheet.as_of.astimezone(NBA_TIMEZONE).date(),
    )


def attempt_match(
    loaded: WriterInput, *, setup: str, model: str, effort: str, prompt_version: str
) -> AttemptMatch:
    return AttemptMatch(
        league_id=loaded.league_id,
        report_kind=loaded.kind,
        report_date=loaded.report_date,
        fact_sheet_id=loaded.sheet_id,
        sheet_hash=loaded.sheet_hash,
        setup=setup,
        model=model,
        effort=effort,
        prompt_version=prompt_version,
    )


@dataclass(frozen=True)
class SavedDraft:
    draft: ReusableDraft
    setup: str
    prompt_version: str  # the prompt that wrote it: the draft's or the rewrite's


def saved_draft(
    session: Session, loaded: WriterInput, *, run_id: str, model: str, effort: str
) -> SavedDraft | None:
    """The draft an earlier run saved for exactly these inputs, or None. A draft accepted only
    after the rewrite was saved under the rewrite prompt's version, so that one is looked up too
    (the first prompt's draft wins)."""
    league = str(loaded.league_id)
    for request in (
        first_request(loaded.briefing, run_id, league),
        rewrite_request(loaded.briefing, ["-"], run_id, league),
    ):
        match = attempt_match(
            loaded,
            setup=request.setup,
            model=model,
            effort=effort,
            prompt_version=request.prompt_version,
        )
        found = brain_attempts.reusable_draft(session, match)
        if found is not None:
            return SavedDraft(found, request.setup, request.prompt_version)
    return None


def attempt_record(
    loaded: WriterInput,
    app_run_id: UUID,
    *,
    purpose: AttemptPurpose,
    model: str,
    effort: str,
    seen: WriterAttempt,
    now: datetime,
) -> BrainAttemptRecord:
    return gateway_record(
        seen.attempt,
        seen.request,
        number=seen.number,
        app_run_id=app_run_id,
        league_id=loaded.league_id,
        purpose=purpose,
        report_kind=loaded.kind,
        report_date=loaded.report_date,
        fact_sheet_id=loaded.sheet_id,
        sheet_hash=loaded.sheet_hash,
        model=model,
        effort=effort,
        draft=seen.draft,
        rules_version=RULES_VERSION,
        rejections=seen.rejections,
        now=now,
    )


def gateway_record(
    attempt: Attempt,
    request: BrainRequest,
    *,
    number: int,
    app_run_id: UUID,
    league_id: UUID,
    purpose: AttemptPurpose,
    report_kind: SheetKind | None,
    report_date: date,
    fact_sheet_id: UUID | None,
    sheet_hash: str,
    model: str,
    effort: str,
    rules_version: str,
    rejections: dict[str, int] | None,
    now: datetime,
    draft: ReportDraft | None = None,
) -> BrainAttemptRecord:
    """One gateway attempt as the attempt log keeps it, whatever was asked."""
    usage = attempt.usage
    # A trace that wasn't sent throws the answer away, so the log says so too.
    outcome = Outcome.TRACE_FAILED if attempt.trace_problem else attempt.outcome
    return BrainAttemptRecord(
        created_at=now,
        app_run_id=app_run_id,
        league_id=league_id,
        purpose=purpose,
        report_kind=report_kind,
        report_date=report_date,
        fact_sheet_id=fact_sheet_id,
        sheet_hash=sheet_hash,
        attempt_number=number,
        setup=request.setup,
        model=model,
        effort=effort,
        prompt_version=request.prompt_version,
        trace_id=attempt.run_id,
        request_id=attempt.request_id,
        outcome=outcome.value,
        input_tokens=usage.input_tokens if usage is not None else None,
        output_tokens=usage.output_tokens if usage is not None else None,
        cache_read_tokens=usage.cache_read_tokens if usage is not None else None,
        cache_write_5m_tokens=usage.cache_write_5m_tokens if usage is not None else None,
        cache_write_1h_tokens=usage.cache_write_1h_tokens if usage is not None else None,
        cost_usd=attempt.cost,
        cost_is_estimate=attempt.cost_is_estimate,
        draft=draft,
        rules_version=rules_version,
        rejections=rejections if outcome is Outcome.OK else None,
    )
