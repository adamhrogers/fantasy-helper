"""Claude's own add of the day, one a league (ADR 0067). The last paid step of the daily run, off
unless asked for, after the engine's work and Claude's words are saved.

    for each league with a report this morning:
    -> a pick already logged today: shown again ($0)
    -> else one question about up to 12 free agents, checked, and logged before the next tip
    -> the report's screen gets the pick beside the numbers'
    -> anything else: the report stays as it is, and the run ends with a warning

Nothing here can cost a report: `add_agent_picks` never raises. It shares the morning's $1 limit
with Claude's words. Reasons and counts only leave this module as text, never a name.
"""

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from fantasy_helper.brain import picks as brain_picks
from fantasy_helper.brain.gateway import Attempt
from fantasy_helper.brain.graph import RunsRequests
from fantasy_helper.domain.brain_attempts import AttemptPurpose
from fantasy_helper.domain.facts import DailyFactSheet, SheetKind
from fantasy_helper.domain.picks import CheckedPick, PickAnswer, PickSheet, PickVerdict
from fantasy_helper.domain.ports import Clock, SystemClock
from fantasy_helper.domain.recommendations import Recommendation
from fantasy_helper.domain.reports import ReportDocument
from fantasy_helper.domain.screens import LeagueScreen
from fantasy_helper.facts.picks import load_pick
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.pipeline.brain_report import TIP_OFF_PASSED, GatewayFactory, Transaction
from fantasy_helper.pipeline.daily import DailyResult, LeagueDaily
from fantasy_helper.pipeline.writer_runs import gateway_record
from fantasy_helper.registry.ai_calls import AiSource, CallOwner
from fantasy_helper.registry.pick_calls import log_pick, logged_pick
from fantasy_helper.reports.picks import agent_pick
from fantasy_helper.storage.repositories import brain_attempts, league_data, nba, players
from fantasy_helper.storage.repositories import reports as saved_reports
from fantasy_helper.storage.tables import PlayerGameStatRow

log = get_logger(__name__)

SETUP = brain_picks.SETUP


class _NoPickError(Exception):
    """No pick for this league. The message is fixed text, safe to show."""


@dataclass
class PickStep:
    """What the step did, as counts and kinds only."""

    due: int = 0  # leagues with a report and calls that aren't on hold
    made: int = 0  # reports now showing a pick
    reused: int = 0  # of those, logged by an earlier run this morning
    agreed: int = 0  # of those, the numbers' pick too
    cost: Decimal = Decimal(0)
    missing: Counter[str] = field(default_factory=Counter)  # why, for each of the others

    def detail(self) -> str:
        text = f"Claude's own add in {self.made} of {self.due} leagues"
        if self.made:
            text += f", {self.agreed} the same as the numbers'"
        if self.reused:
            text += f", {self.reused} from an earlier run"
        return f"{text}, ${self.cost:.4f}."

    def problems(self) -> list[str]:
        return [
            f"Claude's own add is missing in {n} league{'s' if n > 1 else ''}: {why}"
            for why, n in sorted(self.missing.items())
        ]


@dataclass(frozen=True)
class _Due:
    league: LeagueDaily
    report: ReportDocument
    screen: LeagueScreen
    sheet: DailyFactSheet  # the morning's, which every saved attempt has to name


@dataclass
class _Question:
    sheet: PickSheet
    known_players: frozenset[str]


def add_agent_picks(
    result: DailyResult,
    *,
    run_id: UUID,
    model: str,
    effort: str,
    transaction: Transaction,
    make_gateway: GatewayFactory,
    clock: Clock | None = None,
) -> PickStep:
    """One pick for every league of a committed daily run. `result`'s reports are replaced by the
    saved ones, so the page and the push match the database. A league on hold, or whose report
    couldn't be built, isn't asked about: its own warning says why."""
    clock = clock or SystemClock()
    due = [
        _Due(lg, lg.report, lg.report.screen, lg.sheet)
        for lg in result.leagues
        if lg.report is not None
        and lg.report.screen is not None
        and lg.sheet is not None
        and not lg.held
    ]
    step = PickStep(due=len(due))
    if not due:
        return step
    try:
        with transaction() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            ids = [lg.league.id for lg in result.leagues]
            days = {one.sheet.for_date for one in due}
            spent = sum(
                (brain_attempts.scheduled_spend(session, day, ids) for day in days), Decimal(0)
            )
        gateway = make_gateway(spent)
    except Exception as exc:
        log.error("pick_step_not_started", error_type=type(exc).__name__)
        step.missing[f"the step couldn't start ({type(exc).__name__})"] = len(due)
        return step
    fetched = result.news is not None and result.news.failure is None and not result.news.waiting
    box_scores: dict[int, list[PlayerGameStatRow]] = {}  # one load a season for the whole step
    for one in due:
        try:
            _one_league(
                step, one, gateway, run_id=run_id, model=model, effort=effort,
                transaction=transaction, clock=clock, news_complete=fetched,
                box_scores=box_scores,
            )  # fmt: skip
        except _NoPickError as exc:
            step.missing[str(exc)] += 1
            log.warning("pick_not_made", league=str(one.sheet.league_id), reason=str(exc))
        except Exception as exc:
            step.missing[f"it broke ({type(exc).__name__})"] += 1
            log.error("pick_failed", league=str(one.sheet.league_id), error_type=type(exc).__name__)
    return step


def _one_league(
    step: PickStep,
    one: _Due,
    gateway: RunsRequests,
    *,
    run_id: UUID,
    model: str,
    effort: str,
    transaction: Transaction,
    clock: Clock,
    news_complete: bool,
    box_scores: dict[int, list[PlayerGameStatRow]],
) -> None:
    league = one.league.league
    with transaction() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        earlier = logged_pick(session, league.id, SETUP, one.sheet.for_date)
        question = None
        if earlier is None:
            if league.season not in box_scores:
                box_scores[league.season] = nba.box_scores(session, league.season)
                session.expunge_all()  # the next league reads these after this session is gone
            sheet = load_pick(
                session, league, now=clock.now(), box_scores=box_scores[league.season],
                news_complete=news_complete,
            )  # fmt: skip
            if sheet is not None:
                question = _Question(sheet, players.known_names(session).players)
    if earlier is not None:
        with transaction() as session:
            shown = _save_report(session, one, earlier)
        rec = earlier
    elif question is None:
        raise _NoPickError("no free agent to offer, or no game in the next seven days")
    else:
        checked, source = _ask(
            step, one, question, gateway, run_id=run_id, model=model, effort=effort,
            transaction=transaction, clock=clock,
        )  # fmt: skip
        with transaction() as session:
            now = clock.now()
            if now >= question.sheet.first_tip_utc:
                raise _NoPickError(TIP_OFF_PASSED)
            rules = league_data.latest_rules(session, league.id)
            assert rules is not None  # noqa: S101 (the question was built from them)
            rec = log_pick(
                session, league_id=league.id, sheet=question.sheet, checked=checked,
                owner=CallOwner(league.user_id, league.platform, rules[1].format),
                source=source, now=now,
            )  # fmt: skip
            shown = _save_report(session, one, rec)
    one.league.report = shown  # only once it's committed
    step.made += 1
    step.reused += int(earlier is not None)
    step.agreed += int(rec.claim.moves == rec.baseline_call.moves)


def _ask(
    step: PickStep,
    one: _Due,
    question: _Question,
    gateway: RunsRequests,
    *,
    run_id: UUID,
    model: str,
    effort: str,
    transaction: Transaction,
    clock: Clock,
) -> tuple[CheckedPick, AiSource]:
    """One question, no rewrite. Every attempt is saved the moment it ends."""
    request = brain_picks.pick_request(question.sheet, str(run_id), str(one.sheet.league_id))
    asked_hash = hashlib.sha256(request.prompt.encode()).hexdigest()
    seen: list[tuple[PickVerdict, AiSource]] = []
    number = 0

    def save(attempt: Attempt, answer: BaseModel | None) -> None:
        nonlocal number
        number += 1
        verdict = (
            brain_picks.check(answer, question.sheet, known_players=question.known_players)
            if isinstance(answer, PickAnswer)
            else None
        )
        record = gateway_record(
            attempt, request, number=number, app_run_id=run_id, league_id=one.sheet.league_id,
            purpose=AttemptPurpose.PICK, report_kind=SheetKind.DAILY,
            report_date=one.sheet.for_date, fact_sheet_id=one.sheet.id, sheet_hash=asked_hash,
            model=model, effort=effort, rules_version=brain_picks.RULES_VERSION,
            rejections=None if verdict is None else dict(verdict.problems), now=clock.now(),
        )  # fmt: skip
        with transaction() as session:
            brain_attempts.save(session, record)
        if verdict is not None:
            source = AiSource(
                record.id, record.trace_id, record.setup, model, record.prompt_version
            )
            seen.append((verdict, source))

    result = gateway.run(request, on_attempt=save)
    step.cost += result.total_cost
    if not result.ok or not seen:
        raise _NoPickError(f"the model call ended: {result.outcome.value}")
    verdict, source = seen[-1]
    if verdict.checked is None:
        kinds = ", ".join(f"{kind} {n}" for kind, n in verdict.problems.items())
        raise _NoPickError(f"the answer failed the checks ({kinds})")
    return verdict.checked, source


def _save_report(session: Session, one: _Due, rec: Recommendation) -> ReportDocument:
    """The league's report, saved again with the pick on its screen."""
    session.execute(text("SET LOCAL lock_timeout = '15s'"))
    screen = one.screen.model_copy(update={"agent": agent_pick(rec)})
    report = one.report.model_copy(update={"screen": screen})
    return report.model_copy(update={"id": saved_reports.save(session, report)})
