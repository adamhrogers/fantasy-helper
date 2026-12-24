"""The app's only route to Claude (ADR 0038, 0039, 0040).

Every model call goes through `Gateway.run`. It checks the setup, the price and the budget
before anything is sent, makes at most two attempts, traces every attempt, prices every attempt
from the API's own token counts, and throws the answer away if the trace did not arrive.

Nothing here imports a model library or an HTTP client: `Executor` (live.py makes the real one,
tests make fakes) does the call, and `Tracer` (observability.tracing) does the tracing.

Privacy: logs and errors carry the error type, status and request id only. Never a key, a
prompt, an answer or text from the provider.
"""

import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.pricing import TokenUsage, cost_of, worst_case_cost
from fantasy_helper.brain.prompts import RenderedPrompt
from fantasy_helper.observability.logs import get_logger
from fantasy_helper.observability.tracing import mute_third_party_output

log = get_logger(__name__)

MAX_OUTPUT_TOKENS = 16_000
REQUEST_TIMEOUT_SECONDS = 180.0
TRACE_ALLOWANCE_SECONDS = 20.0  # to send an attempt's trace and save its row, under a deadline
INPUT_OVERHEAD_TOKENS = 2_000
MAX_ATTEMPTS = 2  # one try and one retry; the guardrails' rewrite is counted by the caller
MAX_RETRY_AFTER_SECONDS = 30.0
DEFAULT_RETRY_DELAY_SECONDS = 2.0
LEAGUE_TAG_SYNTHETIC = "synthetic"


class Outcome(StrEnum):
    OK = "ok"
    # Stopped before any call
    NO_KEY = "no_key"
    NO_TRACING = "no_tracing"
    BAD_KEY = "bad_key"
    NO_PRICE = "no_price"
    OVER_BUDGET = "over_budget"
    OUT_OF_TIME = "out_of_time"
    HALTED = "halted"
    # The model answered, but not with a usable answer
    REFUSAL = "refusal"
    TRUNCATED = "truncated"
    UNEXPECTED_STOP = "unexpected_stop"
    INVALID_OUTPUT = "invalid_output"
    # The call failed
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    CONNECTION_ERROR = "connection_error"
    TIMEOUT = "timeout"
    REJECTED = "rejected"
    FAILED = "failed"
    # Safety stops that discard the answer
    INPUT_OVER_ESTIMATE = "input_over_estimate"
    COST_OVER_ESTIMATE = "cost_over_estimate"
    TRACE_FAILED = "trace_failed"


_RETRYABLE = frozenset({Outcome.RATE_LIMITED, Outcome.SERVER_ERROR, Outcome.CONNECTION_ERROR})


class ErrorKind(StrEnum):
    RATE_LIMIT = "rate_limit"
    SERVER = "server"
    CONNECTION = "connection"
    TIMEOUT = "timeout"
    REJECTED = "rejected"
    OTHER = "other"


_ERROR_OUTCOME = {
    ErrorKind.RATE_LIMIT: Outcome.RATE_LIMITED,
    ErrorKind.SERVER: Outcome.SERVER_ERROR,
    ErrorKind.CONNECTION: Outcome.CONNECTION_ERROR,
    ErrorKind.TIMEOUT: Outcome.TIMEOUT,
    ErrorKind.REJECTED: Outcome.REJECTED,
    ErrorKind.OTHER: Outcome.FAILED,
}


@dataclass(frozen=True)
class ModelCall:
    """What an executor sends. The request's prompt and schema, plus the exact settings."""

    model: str
    effort: str
    max_tokens: int
    timeout_seconds: float
    prompt: str
    schema: type[BaseModel]
    run_id: uuid.UUID  # the id of the traced run for this attempt


@dataclass(frozen=True)
class ExecutorResponse:
    """What came back. `parsed` is the model's JSON answer, or None if it couldn't be read.
    `usage` is None only when the API reported none."""

    stop_reason: str | None
    usage: TokenUsage | None
    parsed: object | None


class ExecutorError(Exception):
    """A failed call. Carries no provider text: the message is fixed."""

    def __init__(
        self,
        kind: ErrorKind,
        *,
        status_code: int | None = None,
        retry_after: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__("model call failed")
        self.kind = kind
        self.status_code = status_code
        self.retry_after = retry_after
        self.request_id = request_id


T = TypeVar("T")


class Executor(Protocol):
    """Makes one model call. Raises `ExecutorError` for anything that goes wrong. The real one
    is `brain.live.LiveExecutor`; a Batch executor can sit here later (ADR 0010)."""

    def execute(self, call: ModelCall) -> ExecutorResponse: ...

    def key_problem(self) -> str | None:
        """A short reason the key can't be used (never the key itself), or None if it can."""
        ...


class AttemptTrace(Protocol):
    """The trace of one attempt."""

    def call(self, fn: Callable[[], T]) -> T:
        """Runs `fn`; everything traced inside belongs to the attempt, in a context of its own."""
        ...

    def finish(self) -> str | None:
        """Wait for the trace to be sent. None if every part of it arrived, else a short
        reason (never provider text)."""
        ...


class Tracer(Protocol):
    def key_problem(self) -> str | None:
        """A short reason the tracing key can't be used (never the key itself), or None."""
        ...

    def begin(self, run_id: uuid.UUID, tags: dict[str, str]) -> AttemptTrace: ...


@dataclass(frozen=True)
class BrainRequest:
    """One call. The prompt is a `RenderedPrompt`, which only `brain.prompts.render` makes, so
    every request sends a manifest prompt and names its setup and prompt version (ADR 0045)."""

    rendered: RenderedPrompt
    schema: type[BaseModel]
    run_id: str  # the app's run, tagged on every attempt
    league: str  # an internal league id, or "synthetic". Never a league name.
    max_tokens: int = MAX_OUTPUT_TOKENS
    timeout_seconds: float = REQUEST_TIMEOUT_SECONDS

    @property
    def prompt(self) -> str:
        return self.rendered.text

    @property
    def setup(self) -> str:
        return self.rendered.setup

    @property
    def prompt_version(self) -> str:
        """The prompt's manifest label, such as `writer-draft-2`."""
        return self.rendered.label


@dataclass(frozen=True)
class Attempt:
    run_id: uuid.UUID  # also the trace id
    outcome: Outcome
    cost: Decimal
    cost_is_estimate: bool  # True when usage was unknown and the worst case was counted
    seconds: float
    usage: TokenUsage | None
    estimated_input_tokens: int
    status_code: int | None = None
    request_id: str | None = None
    trace_sent: bool = False
    trace_problem: str | None = None


AttemptHook = Callable[[Attempt, BaseModel | None], None]
"""Called right after each attempt ends, with its answer only when the gateway would return it: the
attempt is OK and its trace was sent (otherwise None). The attempt log saves it here (ADR 0047). If
it raises, the attempt was not recorded, so the gateway makes no more calls at all and the answer
is thrown away."""

ATTEMPT_NOT_SAVED = "an attempt could not be saved"


@dataclass(frozen=True)
class GatewayResult:
    outcome: Outcome
    answer: BaseModel | None
    attempts: tuple[Attempt, ...]
    total_cost: Decimal
    max_cost_one_attempt: Decimal | None
    detail: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome is Outcome.OK and self.answer is not None


def estimate_input_tokens(prompt: str, schema: type[BaseModel]) -> int:
    """One token per UTF-8 byte of the prompt and schema, plus overhead. More than any real
    tokenizer produces; A1's `fh brain check` compares it with real usage."""
    schema_text = json.dumps(schema.model_json_schema(), sort_keys=True)
    return len(prompt.encode()) + len(schema_text.encode()) + INPUT_OVERHEAD_TOKENS


_NUMBER = re.compile(r"\d+(\.\d+)?")


def retry_delay_seconds(retry_after: str | None, now: datetime) -> float | None:
    """How long to wait before the retry, or None if there should be no retry. No header means
    a short fixed wait. A header that is present but unreadable, or longer than 30 seconds,
    means no retry. Accepts seconds or an HTTP date."""
    if retry_after is None:
        return DEFAULT_RETRY_DELAY_SECONDS
    text = retry_after.strip()
    if _NUMBER.fullmatch(text):
        delay = float(text)
    else:
        try:
            when = parsedate_to_datetime(text)
            if when.tzinfo is None:
                return None
            delay = max(0.0, (when - now).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
    return delay if delay <= MAX_RETRY_AFTER_SECONDS else None


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Gateway:
    """`executor` is None when there is no Claude key, and `tracer` is None when tracing is not
    configured; either way `run` returns a typed outcome and makes no call.

    `deadline` is a reading of `clock`: no attempt starts unless its whole timeout, and the time to
    send its trace, fit before it. None means no deadline (the commands run by hand)."""

    executor: Executor | None
    tracer: Tracer | None
    budget: Budget
    model: str
    effort: str
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    wall_clock: Callable[[], datetime] = _now
    deadline: float | None = None
    _halted: str | None = field(default=None, init=False)

    def _fits(self, request: BrainRequest, wait: float = 0.0) -> bool:
        """Whether an attempt started after `wait` seconds would end before the deadline."""
        if self.deadline is None:
            return True
        needed = wait + request.timeout_seconds + TRACE_ALLOWANCE_SECONDS
        return self.clock() + needed <= self.deadline

    def run(
        self,
        request: BrainRequest,
        *,
        max_attempts: int = MAX_ATTEMPTS,
        on_attempt: AttemptHook | None = None,
    ) -> GatewayResult:
        # The libraries underneath can log request or provider text, even after this returns (a
        # late trace send): silent for the rest of the process, before anything is sent.
        mute_third_party_output()
        return self._run(request, max_attempts, on_attempt)

    def _run(
        self, request: BrainRequest, max_attempts: int, on_attempt: AttemptHook | None
    ) -> GatewayResult:
        attempts: list[Attempt] = []

        def stop(outcome: Outcome, detail: str, max_cost: Decimal | None = None) -> GatewayResult:
            return self._result(outcome, None, attempts, max_cost, detail)

        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self._halted is not None:
            return stop(Outcome.HALTED, self._halted)
        if self.executor is None:
            return stop(Outcome.NO_KEY, "no Claude key is set")
        if self.tracer is None:
            return stop(Outcome.NO_TRACING, "tracing is not configured")
        # A key that can't be sent is caught here, before anything is built, traced or charged.
        if (problem := self.executor.key_problem()) is not None:
            return stop(Outcome.BAD_KEY, f"the Claude key can't be used: {problem}")
        if (problem := self.tracer.key_problem()) is not None:
            return stop(Outcome.BAD_KEY, f"the LangSmith key can't be used: {problem}")
        if not self._fits(request):
            return stop(Outcome.OUT_OF_TIME, "not enough time left for a call")
        estimated_input = estimate_input_tokens(request.prompt, request.schema)
        max_cost = worst_case_cost(self.model, estimated_input, request.max_tokens)
        if max_cost is None:
            return stop(Outcome.NO_PRICE, "the model has no known price")
        if not self.budget.can_reserve(max_cost):
            return stop(
                Outcome.OVER_BUDGET, "the most this call could cost is over the limit", max_cost
            )

        limit = min(max_attempts, MAX_ATTEMPTS)
        for number in range(1, limit + 1):
            if number > 1 and not self.budget.can_reserve(max_cost):
                return self._result(
                    attempts[-1].outcome, None, attempts, max_cost, "no retry: over the limit"
                )
            run_id = uuid.uuid4()
            try:
                trace = self.tracer.begin(run_id, _tags(request))
            except Exception as exc:
                # No trace can be made, so no call is made (the answer could never be accepted).
                log.error("brain_trace_not_started", error_type=type(exc).__name__)
                if attempts:
                    return self._result(
                        attempts[-1].outcome, None, attempts, max_cost, "no retry: no trace"
                    )
                return stop(Outcome.NO_TRACING, "tracing could not start", max_cost)
            attempt, answer, executor_error = self._attempt(
                self.executor, run_id, trace, request, estimated_input, max_cost
            )
            attempts.append(attempt)
            if on_attempt is not None:
                try:
                    usable = attempt.outcome is Outcome.OK and attempt.trace_problem is None
                    on_attempt(attempt, answer if usable else None)
                except Exception as exc:
                    # Spending that isn't recorded can't be counted: stop every later call.
                    self._halted = ATTEMPT_NOT_SAVED
                    log.error("brain_attempt_not_saved", error_type=type(exc).__name__)
                    return self._result(Outcome.HALTED, None, attempts, max_cost, ATTEMPT_NOT_SAVED)
            if attempt.trace_problem is not None:
                self._halted = "a trace was not sent"
                log.error("brain_trace_failed", reason=attempt.trace_problem)
                return self._result(Outcome.TRACE_FAILED, None, attempts, max_cost, None)
            if attempt.outcome is Outcome.INPUT_OVER_ESTIMATE:
                self._halted = "real input was over the estimate"
                log.error("brain_input_over_estimate")
                return self._result(attempt.outcome, None, attempts, max_cost, None)
            if attempt.outcome is Outcome.COST_OVER_ESTIMATE:
                self._halted = "a call cost more than its reservation"
                log.error("brain_cost_over_estimate")
                return self._result(attempt.outcome, None, attempts, max_cost, None)
            if attempt.outcome is Outcome.OK:
                return self._result(Outcome.OK, answer, attempts, max_cost, None)
            if attempt.outcome not in _RETRYABLE or executor_error is None:
                return self._result(attempt.outcome, None, attempts, max_cost, None)
            delay = retry_delay_seconds(executor_error.retry_after, self.wall_clock())
            if delay is None or number >= limit:
                return self._result(attempt.outcome, None, attempts, max_cost, None)
            if not self._fits(request, delay):
                return self._result(
                    attempt.outcome, None, attempts, max_cost, "no retry: not enough time left"
                )
            self.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    def _attempt(
        self,
        executor: Executor,
        run_id: uuid.UUID,
        trace: AttemptTrace,
        request: BrainRequest,
        estimated_input: int,
        max_cost: Decimal,
    ) -> tuple[Attempt, BaseModel | None, ExecutorError | None]:
        self.budget.reserve(max_cost)
        started = self.clock()
        response: ExecutorResponse | None = None
        error: ExecutorError | None = None
        trace_problem: str | None = None
        seconds = 0.0
        try:
            try:
                model_call = ModelCall(
                    model=self.model,
                    effort=self.effort,
                    max_tokens=request.max_tokens,
                    timeout_seconds=request.timeout_seconds,
                    prompt=request.prompt,
                    schema=request.schema,
                    run_id=run_id,
                )
                response = trace.call(lambda: executor.execute(model_call))
            except ExecutorError as exc:
                error = exc
            except Exception as exc:
                # Never keep the text: it could hold the prompt or the provider's words.
                error = ExecutorError(ErrorKind.OTHER)
                log.error("brain_executor_crashed", error_type=type(exc).__name__)
        finally:
            # Also on Ctrl-C: the trace is checked and its client closed, then the interrupt
            # goes on its way.
            seconds = self.clock() - started
            trace_problem = _finish_trace(trace)

        answer: BaseModel | None = None
        usage = response.usage if response is not None else None
        if response is not None:
            outcome, answer = _read_response(response, request.schema)
        else:
            error = error or ExecutorError(ErrorKind.OTHER)
            outcome = _ERROR_OUTCOME[error.kind]

        # Cost: real usage when we have it, otherwise the worst case, except a 4xx rejection,
        # which the API did not process.
        status = error.status_code if error is not None else None
        rejected = status is not None and 400 <= status < 500
        if usage is not None:
            # The model was priced before the first attempt, so this is never None.
            priced = cost_of(self.model, usage)
            actual, estimate = (max_cost, True) if priced is None else (priced, False)
        elif rejected:
            actual, estimate = Decimal(0), False
        else:
            actual, estimate = max_cost, True
        self.budget.settle(max_cost, actual)

        if (
            usage is not None
            and usage.total_input_tokens > estimated_input
            and trace_problem is None
        ):
            outcome, answer = Outcome.INPUT_OVER_ESTIMATE, None
        elif (
            usage is not None
            and actual > max_cost
            and trace_problem is None
            and outcome is not Outcome.INPUT_OVER_ESTIMATE
        ):
            outcome, answer = Outcome.COST_OVER_ESTIMATE, None
        if trace_problem is not None:
            answer = None  # keep the original outcome on the attempt, drop the answer

        log.info(
            "brain_attempt",
            outcome=str(outcome),
            status=status,
            request_id=error.request_id if error is not None else None,
            seconds=round(seconds, 2),
            cost_is_estimate=estimate,
        )
        attempt = Attempt(
            run_id=run_id,
            outcome=outcome,
            cost=actual,
            cost_is_estimate=estimate,
            seconds=seconds,
            usage=usage,
            estimated_input_tokens=estimated_input,
            status_code=status,
            request_id=error.request_id if error is not None else None,
            trace_sent=trace_problem is None,
            trace_problem=trace_problem,
        )
        return attempt, answer, error

    def _result(
        self,
        outcome: Outcome,
        answer: BaseModel | None,
        attempts: list[Attempt],
        max_cost: Decimal | None,
        detail: str | None,
    ) -> GatewayResult:
        return GatewayResult(
            outcome=outcome,
            answer=answer,
            attempts=tuple(attempts),
            total_cost=sum((a.cost for a in attempts), Decimal(0)),
            max_cost_one_attempt=max_cost,
            detail=detail,
        )


def _tags(request: BrainRequest) -> dict[str, str]:
    return {
        "run": request.run_id,
        "league": request.league,
        "setup": request.setup,
        "prompt": request.prompt_version,
    }


def _finish_trace(trace: AttemptTrace) -> str | None:
    try:
        return trace.finish()
    except Exception as exc:
        log.error("brain_trace_finish_crashed", error_type=type(exc).__name__)
        return "finish_error"


def _read_response(
    response: ExecutorResponse, schema: type[BaseModel]
) -> tuple[Outcome, BaseModel | None]:
    """The stop reason first, then the content."""
    stop = response.stop_reason
    if stop == "refusal":
        return Outcome.REFUSAL, None
    if stop == "max_tokens":
        return Outcome.TRUNCATED, None
    if stop == "schema_enforcement_failed":
        # Opus and Sonnet 5.6: the answer never matched the schema. It may be cut short or empty.
        return Outcome.INVALID_OUTPUT, None
    if stop != "end_turn":
        return Outcome.UNEXPECTED_STOP, None
    if response.parsed is None:
        return Outcome.INVALID_OUTPUT, None
    try:
        return Outcome.OK, schema.model_validate(response.parsed)
    except ValidationError:
        return Outcome.INVALID_OUTPUT, None


__all__ = [
    "Attempt",
    "AttemptTrace",
    "BrainRequest",
    "ErrorKind",
    "Executor",
    "ExecutorError",
    "ExecutorResponse",
    "Gateway",
    "GatewayResult",
    "ModelCall",
    "Outcome",
    "Tracer",
    "estimate_input_tokens",
    "retry_delay_seconds",
]
