"""The writer graph (M4 A3, ADR 0043): write, check, and at most one fresh rewrite. Its prompts
are the `baseline` setup's (ADR 0045).

    write -> check -> (ok) END
                   -> (problems, attempts left) rewrite -> check -> END

`write` and `rewrite` each make one gateway call (the gateway owns retries, budget, cost and
tracing). `check` runs the guardrails. A rewrite starts fresh from the briefing plus the problem
list; it never sees the earlier draft or any earlier thinking.

Attempts are counted across the whole graph: at most `MAX_TOTAL_ATTEMPTS` per league, the
gateway's retry for a temporary error included. The $1 limit and the per-request timeout are the
gateway's, and the budget is shared by both calls.

Whatever goes wrong (a refusal, a cut-off or invalid answer, a draft still failing after the
rewrite, a trace failure, a spending stop, a timeout, or an error in this code), the result is the
engine-only report: the engine's moves and lock calls, with the reasons recorded. `run_writer`
never raises.

`on_attempt` sees every attempt as soon as it ends, numbered across the graph, with its draft only
when that draft passed the guardrails: the attempt log saves it (ADR 0047). If saving fails, the
gateway makes no more calls and the result is the engine-only report.

`reuse` checks a draft saved earlier for exactly these inputs, with no call (ADR 0047).

The graph itself runs with tracing off: only the gateway's attempts are traced, through the
attempt tracer that checks delivery.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from fantasy_helper.brain.briefing import Briefing
from fantasy_helper.brain.draft import SETUP, first_request, rewrite_request
from fantasy_helper.brain.gateway import (
    MAX_ATTEMPTS,
    Attempt,
    AttemptHook,
    BrainRequest,
    GatewayResult,
    Outcome,
)
from fantasy_helper.brain.guardrails import CheckedDraft, Problem, Verdict, check, counts
from fantasy_helper.domain.drafts import ReportDraft
from fantasy_helper.domain.facts import FactLockChoice, FactMove
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.observability.tracing import untraced

log = get_logger(__name__)

MAX_TOTAL_ATTEMPTS = 3  # per league: first write, its retry, and the rewrite
MAX_REWRITES = 1


class RunsRequests(Protocol):
    def run(
        self,
        request: BrainRequest,
        *,
        max_attempts: int = MAX_ATTEMPTS,
        on_attempt: AttemptHook | None = None,
    ) -> GatewayResult: ...


@dataclass(frozen=True)
class WriterAttempt:
    """One attempt, as the attempt log needs it."""

    number: int  # 1 to MAX_TOTAL_ATTEMPTS, across the write, its retry and the rewrite
    request: BrainRequest  # its setup and prompt version
    attempt: Attempt
    draft: ReportDraft | None  # only an accepted draft: answered OK and passed the guardrails
    rejections: dict[str, int] | None = None  # problems by kind; None: there was nothing to check


WriterAttemptHook = Callable[[WriterAttempt], None]


@dataclass(frozen=True)
class WriterResult:
    """A checked draft, or the engine-only report and why."""

    accepted: CheckedDraft | None  # None means: use the engine-only report
    fallback_reasons: tuple[str, ...]  # empty when accepted; never names or league data
    rejections: tuple[Problem, ...]  # every guardrail problem, across both checks
    calls: tuple[GatewayResult, ...]  # one per write or rewrite that reached the gateway
    lock_calls: tuple[FactLockChoice, ...]  # always the engine's calls, accepted or not
    engine_moves: tuple[FactMove, ...]  # the engine's plan, for the engine-only report
    rewrites: int = 0
    setup: str = SETUP
    prompts: tuple[str, ...] = ()  # the manifest label of each prompt sent, such as writer-draft-2

    @property
    def fell_back(self) -> bool:
        return self.accepted is None

    @property
    def cost(self) -> Decimal:
        return sum((c.total_cost for c in self.calls), Decimal(0))

    @property
    def attempts(self) -> int:
        return sum(len(c.attempts) for c in self.calls)

    @property
    def rejection_counts(self) -> dict[str, int]:
        return counts(self.rejections)


class _State(TypedDict, total=False):
    calls: list[GatewayResult]
    verdicts: list[Verdict]
    reasons: list[str]


@dataclass
class _Run:
    gateway: RunsRequests
    briefing: Briefing
    run_id: str
    league: str
    on_attempt: WriterAttemptHook | None = None
    rewrites: int = 0
    prompts: list[str] = field(default_factory=list)
    # Kept here as well as in the state, so an error mid-graph still records what was spent.
    calls: list[GatewayResult] = field(default_factory=list)
    verdicts: list[Verdict] = field(default_factory=list)
    numbered: int = 0
    # The answer the hook already checked, and its verdict, so `check` doesn't do it twice.
    checked: tuple[object, Verdict] | None = None

    def hook(self, request: BrainRequest) -> AttemptHook | None:
        report = self.on_attempt
        if report is None:
            return None

        def seen(attempt: Attempt, answer: object) -> None:
            self.numbered += 1
            draft: ReportDraft | None = None
            rejections: dict[str, int] | None = None
            if attempt.outcome is Outcome.OK and isinstance(answer, ReportDraft):
                verdict = self.verdict(answer)
                draft = answer if verdict.ok else None
                rejections = counts(verdict.problems)
            report(WriterAttempt(self.numbered, request, attempt, draft, rejections))

        return seen

    def verdict(self, answer: object) -> Verdict:
        if self.checked is not None and self.checked[0] is answer:
            return self.checked[1]
        verdict = check(answer, self.briefing)
        self.checked = (answer, verdict)
        return verdict

    def call(self, state: _State, request: BrainRequest, max_attempts: int) -> _State:
        self.prompts.append(request.prompt_version)
        result = self.gateway.run(request, max_attempts=max_attempts, on_attempt=self.hook(request))
        self.calls.append(result)
        calls = [*state.get("calls", []), result]
        if not result.ok:
            return {"calls": calls, "reasons": [f"the model call ended: {result.outcome.value}"]}
        return {"calls": calls}

    def write(self, state: _State) -> _State:
        request = first_request(self.briefing, self.run_id, self.league)
        return self.call(state, request, MAX_ATTEMPTS)

    def check(self, state: _State) -> _State:
        verdict = self.verdict(state["calls"][-1].answer)
        self.verdicts.append(verdict)
        return {"verdicts": [*state.get("verdicts", []), verdict]}

    def rewrite(self, state: _State) -> _State:
        self.rewrites += 1
        problems = [p.message for p in state["verdicts"][-1].problems]
        request = rewrite_request(self.briefing, problems, self.run_id, self.league)
        return self.call(state, request, min(MAX_ATTEMPTS, self.attempts_left(state)))

    def attempts_left(self, state: _State) -> int:
        return MAX_TOTAL_ATTEMPTS - sum(len(c.attempts) for c in state.get("calls", []))

    def after_call(self, state: _State) -> str:
        return END if state.get("reasons") else "check"

    def after_check(self, state: _State) -> str:
        if state["verdicts"][-1].ok:
            return END
        if self.rewrites < MAX_REWRITES and self.attempts_left(state) >= 1:
            return "rewrite"
        return END


def _build(run: _Run) -> Any:
    graph = StateGraph(_State)
    graph.add_node("write", run.write)
    graph.add_node("check", run.check)
    graph.add_node("rewrite", run.rewrite)
    graph.add_edge(START, "write")
    graph.add_conditional_edges("write", run.after_call, ["check", END])
    graph.add_conditional_edges("check", run.after_check, ["rewrite", END])
    graph.add_conditional_edges("rewrite", run.after_call, ["check", END])
    return graph.compile()


def _final_reasons(state: _State, rewrites: int) -> list[str]:
    reasons = list(state.get("reasons", []))
    verdicts = state.get("verdicts", [])
    if verdicts and not verdicts[-1].ok and not reasons:
        if rewrites:
            reasons.append("the draft still failed the guardrails after the rewrite")
        else:
            reasons.append("the draft failed the guardrails and no attempt was left to rewrite")
    return reasons


def run_writer(
    gateway: RunsRequests,
    briefing: Briefing,
    run_id: str,
    league: str,
    *,
    on_attempt: WriterAttemptHook | None = None,
) -> WriterResult:
    """One league's draft: a checked draft, or the engine-only report with its reasons. Never
    raises. `league` is an internal id or `synthetic`, never a name."""
    run = _Run(gateway, briefing, run_id, league, on_attempt)
    reasons: list[str]
    try:
        graph = _build(run)
        state: _State = untraced(lambda: graph.invoke({}))
        reasons = _final_reasons(state, run.rewrites)
    except Exception as exc:  # the engine-only report must survive anything here
        reasons = [f"error in the writer: {type(exc).__name__}"]

    verdicts = run.verdicts
    accepted = verdicts[-1].checked if verdicts and not reasons else None
    if accepted is None and not reasons:
        reasons = ["no checked draft"]
    result = WriterResult(
        accepted=accepted,
        fallback_reasons=tuple(reasons),
        rejections=tuple(p for v in verdicts for p in v.problems),
        calls=tuple(run.calls),
        lock_calls=tuple(lock.choice for lock in briefing.locks),
        engine_moves=briefing.engine_moves,
        rewrites=run.rewrites,
        prompts=tuple(run.prompts),
    )
    if result.fell_back:
        log.warning(
            "writer_fallback",
            league=league,
            reasons=list(result.fallback_reasons),
            cost=str(result.cost),
            attempts=result.attempts,
            rewrites=result.rewrites,
            rejections=result.rejection_counts,
        )
    else:
        log.info(
            "writer_accepted",
            league=league,
            cost=str(result.cost),
            attempts=result.attempts,
            rewrites=result.rewrites,
            rejections=result.rejection_counts,
        )
    return result


def reuse(briefing: Briefing, draft: ReportDraft) -> WriterResult:
    """A draft saved earlier for exactly these inputs (ADR 0047), checked again: code fills its
    numbers from this briefing. No call, no cost. If it no longer passes, the engine-only report."""
    verdict = check(draft, briefing)
    return WriterResult(
        accepted=verdict.checked,
        fallback_reasons=() if verdict.ok else ("the saved draft no longer passes the guardrails",),
        rejections=verdict.problems,
        calls=(),
        lock_calls=tuple(lock.choice for lock in briefing.locks),
        engine_moves=briefing.engine_moves,
    )
