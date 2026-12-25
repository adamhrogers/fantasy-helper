"""The AI step of the daily run (M4 B2, ADR 0052): after the engine's reports and calls are
committed, the writer drafts each league's words from its saved daily sheet, and an accepted draft
replaces that league's report.

    the engine's run is committed
    -> for each league: a draft saved for exactly these inputs ($0), or the writer (at most
       three attempts, each saved to the attempt log as it ends)
    -> accepted: one short transaction logs the AI's calls and replaces the report
    -> anything else: the engine's report stays, and the run ends with a warning

Nothing here can cost a report: every failure, expected or not, leaves the engine's report exactly
as it was committed. `add_ai_words` never raises. The $1 limit is shared by every league and every
rerun of the same report date (ADR 0047), and one gateway serves the whole step, so a trace that
isn't sent or an attempt that isn't saved stops the calls for the leagues after it too.

Reasons and counts only leave this module as text: never a name, a number from a sheet, or an
exception's message.
"""

from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.orm import Session

from fantasy_helper.brain.graph import (
    RunsRequests,
    WriterAttempt,
    WriterResult,
    reuse,
    run_writer,
)
from fantasy_helper.brain.guardrails import CheckedDraft, ItemKind
from fantasy_helper.domain.brain_attempts import AttemptPurpose
from fantasy_helper.domain.drafts import ReportDraft
from fantasy_helper.domain.facts import DailyFactSheet, SheetKind
from fantasy_helper.domain.ports import Clock, SystemClock
from fantasy_helper.domain.recommendations import Recommendation
from fantasy_helper.domain.reports import ReportDocument
from fantasy_helper.engine.stream_lineups import choice_lineups
from fantasy_helper.facts.weekly import WeeklySheet
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.daily import DailyResult, LeagueDaily
from fantasy_helper.pipeline.stream_calls import lineups_json, week_window
from fantasy_helper.pipeline.writer_runs import (
    SavedDraft,
    WriterInput,
    attempt_record,
    saved_draft,
    writer_input,
)
from fantasy_helper.registry.ai_calls import AiSource, CallOwner, log_ai_moves
from fantasy_helper.reports.ai import AiPick, AiWords, ai_report
from fantasy_helper.storage.repositories import brain_attempts, players
from fantasy_helper.storage.repositories import reports as saved_reports

log = get_logger(__name__)

Transaction = Callable[[], AbstractContextManager[Session]]
GatewayFactory = Callable[[Decimal], RunsRequests]
"""Builds the step's one gateway, given what earlier runs of this report date already cost."""

TIP_OFF_PASSED = "tip-off passed before the picks could be logged"


class _NotUsedError(Exception):
    """An accepted draft that can't be used. The message is fixed text, safe to show."""


@dataclass
class AiStep:
    """What the step did, as counts and kinds only."""

    due: int = 0  # leagues with a report and something to write about
    written: int = 0  # reports now carrying the AI's words
    reused: int = 0  # of those, from a draft saved earlier
    picks: int = 0
    cost: Decimal = Decimal(0)
    kept_engine: Counter[str] = field(default_factory=Counter)  # why, for each of the others

    def detail(self) -> str:
        text = f"Claude wrote {self.written} of {self.due} reports, {self.picks} picks"
        if self.reused:
            text += f", {self.reused} from saved drafts"
        return f"{text}, ${self.cost:.4f}."

    def problems(self) -> list[str]:
        return [
            f"Claude's words are missing from {n} report{'s' if n > 1 else ''} (the engine's "
            f"report stands): {why}"
            for why, n in sorted(self.kept_engine.items())
        ]


@dataclass(frozen=True)
class _Due:
    league: LeagueDaily
    report: ReportDocument
    sheet: DailyFactSheet
    loaded: WriterInput
    earlier: SavedDraft | None


@dataclass(frozen=True)
class _Accepted:
    draft: ReportDraft
    checked: CheckedDraft
    source: AiSource


def add_ai_words(
    result: DailyResult,
    *,
    run_id: UUID,
    model: str,
    effort: str,
    transaction: Transaction,
    make_gateway: GatewayFactory,
    clock: Clock | None = None,
) -> AiStep:
    """Draft and save the words for every league of a committed daily run. `result`'s reports are
    replaced by the saved ones, so the page and the push match the database."""
    clock = clock or SystemClock()
    step = AiStep()
    try:
        due, spent = _load(result, transaction, run_id=run_id, model=model, effort=effort)
        step.due = len(due)
        if not due:
            return step
        gateway = make_gateway(spent)
    except Exception as exc:
        log.error("ai_step_not_started", error_type=type(exc).__name__)
        step.due = step.due or len(result.reports)
        if step.due:
            step.kept_engine[f"the step couldn't start ({type(exc).__name__})"] = step.due
        return step
    for one in due:
        try:
            _one_league(
                step, one, gateway, run_id=run_id, model=model, effort=effort,
                transaction=transaction, clock=clock,
            )  # fmt: skip
        except _NotUsedError as exc:
            step.kept_engine[str(exc)] += 1
            log.warning("ai_draft_not_used", league=str(one.sheet.league_id), reason=str(exc))
        except Exception as exc:
            step.kept_engine[f"the draft couldn't be saved ({type(exc).__name__})"] += 1
            log.error(
                "ai_report_failed", league=str(one.sheet.league_id), error_type=type(exc).__name__
            )
    return step


def _load(
    result: DailyResult, transaction: Transaction, *, run_id: UUID, model: str, effort: str
) -> tuple[list[_Due], Decimal]:
    """Everything the drafts need, read before any call is made. A league without a saved sheet
    has its own warning already; one with nothing to explain keeps the engine's report."""
    ready = [
        (lg, lg.report, lg.sheet)
        for lg in result.leagues
        if lg.report is not None and lg.sheet is not None
    ]
    if not ready:
        return [], Decimal(0)
    due: list[_Due] = []
    with transaction() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        names = players.known_names(session)
        for lg, report, sheet in ready:
            loaded = writer_input(sheet, names)
            if not loaded.briefing.candidates():
                continue
            earlier = saved_draft(session, loaded, run_id=str(run_id), model=model, effort=effort)
            due.append(_Due(lg, report, sheet, loaded, earlier))
        spent = sum(
            (
                brain_attempts.spent_on(
                    session,
                    purpose=AttemptPurpose.REPORT,
                    report_kind=SheetKind.DAILY,
                    report_date=day,
                    league_ids=[lg.league.id for lg in result.leagues],
                )
                for day in {one.sheet.for_date for one in due}
            ),
            Decimal(0),
        )
    return due, spent


def _one_league(
    step: AiStep,
    one: _Due,
    gateway: RunsRequests,
    *,
    run_id: UUID,
    model: str,
    effort: str,
    transaction: Transaction,
    clock: Clock,
) -> None:
    accepted = _saved_words(one, model)
    reused = accepted is not None
    if accepted is None:
        written, accepted = _write(
            one, gateway, run_id=run_id, model=model, effort=effort, transaction=transaction,
            clock=clock,
        )  # fmt: skip
        step.cost += written.cost
        if accepted is None:
            raise _NotUsedError("; ".join(written.fallback_reasons))
    with transaction() as session:
        # Another run holding the report's row must not hold this one up past its time limit.
        session.execute(text("SET LOCAL lock_timeout = '15s'"))
        now = clock.now()
        picks = _log_picks(session, one, accepted, clock=clock)
        report = ai_report(one.report, _words(accepted.checked, picks), one.sheet.adds)
        report = report.model_copy(update={"generated_at": now})
        report = report.model_copy(update={"id": saved_reports.save(session, report)})
    # Only now that it's committed: the page and the push show what the database holds.
    one.league.report = report
    step.written += 1
    step.reused += int(reused)
    step.picks += len(picks)


def _saved_words(one: _Due, model: str) -> _Accepted | None:
    """The words from a draft saved for exactly these inputs, checked again, or None."""
    if one.earlier is None:
        return None
    saved = one.earlier.draft
    checked = reuse(one.loaded.briefing, saved.draft).accepted
    if checked is None:
        return None  # the guardrails got stricter since: write a new one
    source = AiSource(
        saved.attempt_id, saved.trace_id, one.earlier.setup, model, one.earlier.prompt_version
    )
    return _Accepted(saved.draft, checked, source)


def _write(
    one: _Due,
    gateway: RunsRequests,
    *,
    run_id: UUID,
    model: str,
    effort: str,
    transaction: Transaction,
    clock: Clock,
) -> tuple[WriterResult, _Accepted | None]:
    winner: list[tuple[ReportDraft, AiSource]] = []

    def save(seen: WriterAttempt) -> None:
        record = attempt_record(
            one.loaded, run_id, purpose=AttemptPurpose.REPORT, model=model, effort=effort,
            seen=seen, now=clock.now(),
        )  # fmt: skip
        with transaction() as session:
            brain_attempts.save(session, record)
        if seen.draft is not None:
            source = AiSource(
                record.id, record.trace_id, record.setup, model, record.prompt_version
            )
            winner.append((seen.draft, source))

    result = run_writer(
        gateway, one.loaded.briefing, str(run_id), str(one.loaded.league_id), on_attempt=save
    )
    if result.accepted is None:
        return result, None
    draft, source = winner[-1]
    return result, _Accepted(draft, result.accepted, source)


def _log_picks(
    session: Session, one: _Due, accepted: _Accepted, *, clock: Clock
) -> tuple[AiPick, ...]:
    """Log the kept moves, with the lineups they're graded on, and pair each with its words. All
    of them or none: past tip-off, a report must not show a pick that was never logged."""
    if not accepted.draft.moves:
        return ()
    if one.league.week is None:
        raise ValueError("a sheet with moves has a week")
    league = one.league.league
    calls = log_ai_moves(
        session,
        sheet=one.sheet,
        draft=accepted.draft,
        source=accepted.source,
        owner=CallOwner(one.report.user_id, league.platform, one.league.week.rules.format),
        window=week_window(one.league.week),
        calendar_week=one.league.week.calendar_week,
        now=clock.now(),
        lineups=pick_lineups(one.sheet, one.league.week, accepted.draft.moves),
    )
    if len(calls) != len(accepted.checked.moves):
        raise _NotUsedError(TIP_OFF_PASSED)
    return _picks(accepted.checked, calls)


def pick_lineups(
    sheet: DailyFactSheet, week: WeeklySheet, moves: tuple[str, ...]
) -> dict[str, JsonValue]:
    """Each kept move's saved lineups, by move id, against the engine's plan. `week` is the sorted
    copy the sheet's moves were scored from, so ties break the same way."""
    by_id = {m.id: m for m in sheet.moves}
    lines = choice_lineups(
        [p.week for p in week.mine.active],
        [fa.week for fa in week.free_agents],
        week.rules.roster_slots,
        [(by_id[mid].add, by_id[mid].drop) for mid in moves],
        [(m.add, m.drop) for m in sheet.engine_plan],
    )
    return {mid: lineups_json(one) for mid, one in zip(moves, lines, strict=True)}


def _picks(checked: CheckedDraft, calls: list[Recommendation]) -> tuple[AiPick, ...]:
    items = {item.candidate_id: item for item in checked.items}
    return tuple(
        AiPick(
            call=call,
            add_name=move.add_name,
            drop_name=move.drop_name,
            gain=move.gain,
            games_added=move.games_added,
            text=items[move.id].text,
            challenge=items[move.id].challenge,
            confidence=items[move.id].confidence,
        )
        for move, call in zip(checked.moves, calls, strict=True)
    )


def _words(checked: CheckedDraft, picks: tuple[AiPick, ...]) -> AiWords:
    # The briefing numbers the lock calls l1, l2, ... in the order the checked draft holds them.
    players_by_lock = {f"l{n}": c.player_id for n, c in enumerate(checked.lock_calls, start=1)}
    return AiWords(
        summary=checked.summary,
        picks=picks,
        recap=next((i.text for i in checked.items if i.kind is ItemKind.RECAP), None),
        locks={
            players_by_lock[i.candidate_id]: i.text
            for i in checked.items
            if i.kind is ItemKind.LOCK
        },
    )
