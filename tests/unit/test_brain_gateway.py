"""The gateway's rules, tested with fake executors and a fake tracer (no network at all)."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import CheckAnswer, check_request
from fantasy_helper.brain.gateway import (
    ATTEMPT_NOT_SAVED,
    TRACE_ALLOWANCE_SECONDS,
    Attempt,
    ErrorKind,
    ExecutorError,
    ExecutorResponse,
    Gateway,
    Outcome,
    estimate_input_tokens,
    retry_delay_seconds,
)
from fantasy_helper.brain.pricing import TokenUsage, cost_of, worst_case_cost
from fantasy_helper.observability.tracing import TRACE_SEND_TIMEOUT_SECONDS
from tests.fake_brain import GOOD, FakeExecutor, FakeTrace, FakeTracer, err, ok

MODEL = "claude-sonnet-5-6"
SECRET = "SECRET-PROMPT-OR-PROVIDER-WORDS"  # noqa: S105
NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)


def make(
    executor: FakeExecutor | None,
    tracer: FakeTracer | None = None,
    *,
    limit: str = "1.00",
    model: str = MODEL,
    sleeps: list[float] | None = None,
) -> Gateway:
    slept = sleeps if sleeps is not None else []
    return Gateway(
        executor=executor,
        tracer=tracer if tracer is not None else FakeTracer(),
        budget=Budget(Decimal(limit)),
        model=model,
        effort="medium",
        clock=iter(float(n) for n in range(0, 1000, 2)).__next__,
        sleep=slept.append,
        wall_clock=lambda: NOW,
    )


REQUEST = check_request("run-1")


# --- the happy path -----------------------------------------------------------------------------


def test_success_returns_the_checked_answer_and_prices_the_usage() -> None:
    usage = TokenUsage(300, 500, cache_read_tokens=200)
    executor = FakeExecutor(ok(usage=usage))
    result = make(executor).run(REQUEST)
    assert result.ok
    assert result.outcome is Outcome.OK
    assert result.answer == CheckAnswer(**GOOD)
    assert len(result.attempts) == 1
    attempt = result.attempts[0]
    assert attempt.cost == cost_of(MODEL, usage) == result.total_cost
    assert not attempt.cost_is_estimate
    assert attempt.trace_sent
    assert attempt.seconds == 2.0
    call = executor.calls[0]
    assert (call.model, call.effort, call.max_tokens, call.timeout_seconds) == (
        MODEL,
        "medium",
        16_000,
        180.0,
    )
    assert call.run_id == attempt.run_id


def test_every_attempt_is_traced_with_its_own_id_and_the_required_tags() -> None:
    tracer = FakeTracer()
    gateway = make(FakeExecutor(err(ErrorKind.SERVER, 500), ok()), tracer)
    result = gateway.run(REQUEST)
    assert result.ok
    assert len(tracer.begun) == 2
    ids = [run_id for run_id, _ in tracer.begun]
    assert ids[0] != ids[1]
    assert ids == [a.run_id for a in result.attempts]
    for _, tags in tracer.begun:
        assert tags == {
            "run": "run-1",
            "league": "synthetic",
            "setup": "brain-check",
            "prompt": "check-1",
        }


# --- nothing is called when setup or budget checks fail -----------------------------------------


@pytest.mark.parametrize(
    ("executor", "tracer", "model", "limit", "outcome"),
    [
        (None, FakeTracer(), MODEL, "1.00", Outcome.NO_KEY),
        (FakeExecutor(), None, MODEL, "1.00", Outcome.NO_TRACING),
        (FakeExecutor(), FakeTracer(), "claude-unknown-9", "1.00", Outcome.NO_PRICE),
        (FakeExecutor(), FakeTracer(), MODEL, "0.01", Outcome.OVER_BUDGET),
    ],
)
def test_preflight_failures_make_no_call(
    executor: FakeExecutor | None,
    tracer: FakeTracer | None,
    model: str,
    limit: str,
    outcome: Outcome,
) -> None:
    gateway = Gateway(
        executor=executor,
        tracer=tracer,
        budget=Budget(Decimal(limit)),
        model=model,
        effort="medium",
    )
    result = gateway.run(REQUEST)
    assert result.outcome is outcome
    assert result.attempts == ()
    assert result.total_cost == 0
    assert result.answer is None
    if executor is not None:
        assert executor.calls == []
    if isinstance(tracer, FakeTracer):
        assert tracer.begun == []


def test_over_budget_reports_the_worst_case() -> None:
    result = make(FakeExecutor(), limit="0.01").run(REQUEST)
    expected = worst_case_cost(MODEL, estimate_input_tokens(REQUEST.prompt, CheckAnswer), 16_000)
    assert result.max_cost_one_attempt == expected


# --- the model answered, but not with a usable answer -------------------------------------------


@pytest.mark.parametrize(
    ("response", "outcome"),
    [
        (ok(stop="refusal"), Outcome.REFUSAL),
        (ok(stop="max_tokens"), Outcome.TRUNCATED),
        (ok(stop="pause_turn"), Outcome.UNEXPECTED_STOP),
        (ok(stop="model_context_window_exceeded"), Outcome.UNEXPECTED_STOP),
        (ok(stop="tool_use"), Outcome.UNEXPECTED_STOP),
        (ok(stop=None), Outcome.UNEXPECTED_STOP),
        (ok(stop="schema_enforcement_failed"), Outcome.INVALID_OUTPUT),
        (ok(stop="schema_enforcement_failed", parsed=None), Outcome.INVALID_OUTPUT),
        (ok(parsed=None), Outcome.INVALID_OUTPUT),
        (ok(parsed={"player": "Ada Example"}), Outcome.INVALID_OUTPUT),
        (ok(parsed={**GOOD, "extra": 1}), Outcome.INVALID_OUTPUT),
    ],
)
def test_unusable_answers_have_their_own_outcome_and_still_record_usage(
    response: ExecutorResponse, outcome: Outcome
) -> None:
    executor = FakeExecutor(response)
    result = make(executor).run(REQUEST)
    assert result.outcome is outcome
    assert result.answer is None
    assert len(executor.calls) == 1  # never retried
    assert result.attempts[0].usage == TokenUsage(100, 20)
    assert result.total_cost == cost_of(MODEL, TokenUsage(100, 20))


def test_a_refusal_with_a_valid_looking_answer_is_still_a_refusal() -> None:
    result = make(FakeExecutor(ok(parsed=GOOD, stop="refusal"))).run(REQUEST)
    assert result.outcome is Outcome.REFUSAL
    assert result.answer is None


# --- retries -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "first",
    [
        err(ErrorKind.RATE_LIMIT, 429, "5"),
        err(ErrorKind.SERVER, 500),
        err(ErrorKind.SERVER, 529),
        err(ErrorKind.CONNECTION),
    ],
)
def test_one_retry_after_a_temporary_error(first: ExecutorError) -> None:
    sleeps: list[float] = []
    executor = FakeExecutor(first, ok())
    result = make(executor, sleeps=sleeps).run(REQUEST)
    assert result.ok
    assert len(result.attempts) == 2
    assert len(executor.calls) == 2
    assert sleeps == [5.0 if first.retry_after else 2.0]


def test_at_most_one_retry() -> None:
    executor = FakeExecutor(err(ErrorKind.SERVER, 500), err(ErrorKind.SERVER, 502), ok())
    result = make(executor).run(REQUEST)
    assert result.outcome is Outcome.SERVER_ERROR
    assert len(executor.calls) == 2


def test_the_caller_can_lower_the_attempt_limit() -> None:
    executor = FakeExecutor(err(ErrorKind.SERVER, 500), ok())
    result = make(executor).run(REQUEST, max_attempts=1)
    assert result.outcome is Outcome.SERVER_ERROR
    assert len(executor.calls) == 1


def test_the_attempt_limit_cannot_be_raised_above_two() -> None:
    executor = FakeExecutor(*[err(ErrorKind.SERVER, 500)] * 5)
    make(executor).run(REQUEST, max_attempts=5)
    assert len(executor.calls) == 2


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (err(ErrorKind.TIMEOUT), Outcome.TIMEOUT),
        (err(ErrorKind.REJECTED, 400), Outcome.REJECTED),
        (err(ErrorKind.REJECTED, 401), Outcome.REJECTED),
        (err(ErrorKind.REJECTED, 404), Outcome.REJECTED),
        (err(ErrorKind.OTHER), Outcome.FAILED),
    ],
)
def test_these_errors_are_never_retried(error: ExecutorError, outcome: Outcome) -> None:
    executor = FakeExecutor(error, ok())
    result = make(executor).run(REQUEST)
    assert result.outcome is outcome
    assert len(executor.calls) == 1


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, 2.0),
        ("0", 0.0),
        ("7", 7.0),
        ("30", 30.0),
        ("30.0", 30.0),
        ("30.5", None),
        ("31", None),
        ("120", None),
        ("", None),
        ("soon", None),
        ("-5", None),
        ("nan", None),
        ("inf", None),
        ("1e3", None),
        ("Sun, 29 Nov 2026 12:00:20 GMT", 20.0),
        ("Sun, 29 Nov 2026 12:00:30 GMT", 30.0),
        ("Sun, 29 Nov 2026 12:00:31 GMT", None),
        ("Sun, 29 Nov 2026 11:00:00 GMT", 0.0),  # already past: retry now
        ("Sun, 29 Nov 2026 12:00:20", None),  # no zone: unreadable
        ("29 Nov", None),
    ],
)
def test_retry_after(header: str | None, expected: float | None) -> None:
    assert retry_delay_seconds(header, NOW) == expected


def test_a_retry_after_over_30_seconds_means_no_retry() -> None:
    executor = FakeExecutor(err(ErrorKind.RATE_LIMIT, 429, "31"), ok())
    sleeps: list[float] = []
    result = make(executor, sleeps=sleeps).run(REQUEST)
    assert result.outcome is Outcome.RATE_LIMITED
    assert len(executor.calls) == 1
    assert sleeps == []


def test_an_unreadable_retry_after_means_no_retry() -> None:
    executor = FakeExecutor(err(ErrorKind.RATE_LIMIT, 429, "later"), ok())
    result = make(executor).run(REQUEST)
    assert result.outcome is Outcome.RATE_LIMITED
    assert len(executor.calls) == 1


def test_a_retry_checks_the_budget_first() -> None:
    worst = worst_case_cost(MODEL, estimate_input_tokens(REQUEST.prompt, CheckAnswer), 16_000)
    assert worst is not None
    executor = FakeExecutor(err(ErrorKind.SERVER, 500), ok())
    sleeps: list[float] = []
    # Room for one attempt and a bit: the failed attempt (usage unknown) is counted in full.
    result = make(executor, limit=str(worst * Decimal("1.5")), sleeps=sleeps).run(REQUEST)
    assert result.outcome is Outcome.SERVER_ERROR
    assert len(executor.calls) == 1
    assert result.detail is not None
    assert "limit" in result.detail


# --- cost ----------------------------------------------------------------------------------------


def _worst() -> Decimal:
    value = worst_case_cost(MODEL, estimate_input_tokens(REQUEST.prompt, CheckAnswer), 16_000)
    assert value is not None
    return value


def test_missing_usage_counts_the_full_reservation() -> None:
    response = ExecutorResponse(stop_reason="end_turn", usage=None, parsed=GOOD)
    result = make(FakeExecutor(response)).run(REQUEST)
    attempt = result.attempts[0]
    assert result.ok  # the answer is usable, the cost is just unknown
    assert attempt.cost == _worst()
    assert attempt.cost_is_estimate
    assert attempt.usage is None


@pytest.mark.parametrize(
    "error", [err(ErrorKind.SERVER, 500), err(ErrorKind.CONNECTION), err(ErrorKind.TIMEOUT)]
)
def test_a_failure_without_usage_counts_the_full_reservation(error: ExecutorError) -> None:
    result = make(FakeExecutor(error)).run(REQUEST, max_attempts=1)
    assert result.total_cost == _worst()
    assert result.attempts[0].cost_is_estimate


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 429])
def test_a_4xx_rejection_costs_nothing(status: int) -> None:
    kind = ErrorKind.RATE_LIMIT if status == 429 else ErrorKind.REJECTED
    result = make(FakeExecutor(err(kind, status))).run(REQUEST, max_attempts=1)
    assert result.total_cost == 0
    assert not result.attempts[0].cost_is_estimate


def test_the_total_is_the_sum_of_every_attempt_including_failed_ones() -> None:
    usage = TokenUsage(500, 300)
    result = make(FakeExecutor(err(ErrorKind.SERVER, 500), ok(usage=usage))).run(REQUEST)
    assert result.total_cost == _worst() + (cost_of(MODEL, usage) or 0)


def test_the_budget_is_spent_across_calls_on_one_gateway() -> None:
    worst = _worst()
    gateway = make(FakeExecutor(err(ErrorKind.SERVER, 500)), limit=str(worst * Decimal("1.5")))
    gateway.run(REQUEST, max_attempts=1)  # counted in full
    second = gateway.run(REQUEST)
    assert second.outcome is Outcome.OVER_BUDGET
    assert second.attempts == ()


def test_input_over_the_estimate_is_a_clear_failure_and_stops_all_calls() -> None:
    estimate = estimate_input_tokens(REQUEST.prompt, CheckAnswer)
    usage = TokenUsage(estimate + 1, 20)
    executor = FakeExecutor(ok(usage=usage), ok())
    gateway = make(executor)
    result = gateway.run(REQUEST)
    assert result.outcome is Outcome.INPUT_OVER_ESTIMATE
    assert result.answer is None
    assert result.attempts[0].cost == cost_of(MODEL, usage)  # the real cost is kept
    again = gateway.run(REQUEST)
    assert again.outcome is Outcome.HALTED
    assert len(executor.calls) == 1


def test_input_equal_to_the_estimate_is_fine() -> None:
    estimate = estimate_input_tokens(REQUEST.prompt, CheckAnswer)
    result = make(FakeExecutor(ok(usage=TokenUsage(estimate - 10, 20, cache_read_tokens=10)))).run(
        REQUEST
    )
    assert result.ok


def test_cache_tokens_count_towards_the_input_estimate() -> None:
    estimate = estimate_input_tokens(REQUEST.prompt, CheckAnswer)
    usage = TokenUsage(1, 20, cache_write_5m_tokens=estimate)
    result = make(FakeExecutor(ok(usage=usage))).run(REQUEST)
    assert result.outcome is Outcome.INPUT_OVER_ESTIMATE


def test_the_estimate_counts_a_token_per_byte_plus_overhead() -> None:
    assert estimate_input_tokens("héllo", CheckAnswer) - estimate_input_tokens(
        "", CheckAnswer
    ) == len("héllo".encode())
    assert estimate_input_tokens("", CheckAnswer) > 2000


# --- trace failures ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "problem", ["send_error", "timeout", "dropped", "incomplete", RuntimeError(SECRET)]
)
def test_a_trace_that_was_not_sent_discards_the_answer_but_keeps_cost_and_outcome(
    problem: str | Exception,
) -> None:
    usage = TokenUsage(700, 40)
    executor = FakeExecutor(ok(usage=usage), ok())
    gateway = make(executor, FakeTracer(problem))
    result = gateway.run(REQUEST)
    assert result.outcome is Outcome.TRACE_FAILED
    assert result.answer is None
    assert not result.ok
    attempt = result.attempts[0]
    assert attempt.outcome is Outcome.OK  # what happened before the trace failed
    assert attempt.cost == cost_of(MODEL, usage)
    assert not attempt.trace_sent
    assert gateway.run(REQUEST).outcome is Outcome.HALTED  # no more calls, ever
    assert len(executor.calls) == 1


def test_a_trace_failure_prevents_the_retry() -> None:
    executor = FakeExecutor(err(ErrorKind.SERVER, 500), ok())
    result = make(executor, FakeTracer("send_error")).run(REQUEST)
    assert result.outcome is Outcome.TRACE_FAILED
    assert len(executor.calls) == 1
    assert result.attempts[0].outcome is Outcome.SERVER_ERROR
    assert result.total_cost == _worst()


def test_a_trace_failure_on_the_retry_discards_its_answer() -> None:
    executor = FakeExecutor(err(ErrorKind.SERVER, 500), ok())
    result = make(executor, FakeTracer(None, "timeout")).run(REQUEST)
    assert result.outcome is Outcome.TRACE_FAILED
    assert result.answer is None
    assert [a.trace_sent for a in result.attempts] == [True, False]


# --- privacy -------------------------------------------------------------------------------------


def test_an_unexpected_crash_never_leaks_its_text(capsys: pytest.CaptureFixture[str]) -> None:
    executor = FakeExecutor(RuntimeError(SECRET))
    result = make(executor, FakeTracer(RuntimeError(SECRET))).run(REQUEST)
    assert result.outcome is Outcome.TRACE_FAILED
    result = make(FakeExecutor(RuntimeError(SECRET))).run(REQUEST)
    assert result.outcome is Outcome.FAILED
    seen = capsys.readouterr()
    assert SECRET not in seen.out
    assert SECRET not in seen.err
    assert SECRET not in repr(result)
    assert SECRET not in str(result.detail)


def test_the_executor_error_has_a_fixed_message() -> None:
    assert str(ExecutorError(ErrorKind.SERVER, status_code=500)) == "model call failed"


def test_a_trace_that_cannot_start_means_no_call() -> None:
    class BrokenTracer:
        def key_problem(self) -> str | None:
            return None

        def begin(self, run_id: uuid.UUID, tags: dict[str, str]) -> FakeTrace:
            raise RuntimeError(SECRET)

    executor = FakeExecutor(ok())
    gateway = Gateway(
        executor=executor,
        tracer=BrokenTracer(),
        budget=Budget(Decimal("1.00")),
        model=MODEL,
        effort="medium",
    )
    result = gateway.run(REQUEST)
    assert result.outcome is Outcome.NO_TRACING
    assert executor.calls == []
    assert gateway.budget.committed == 0  # nothing was reserved
    assert SECRET not in repr(result)


# --- keys, attempt limits, and the cost of an answer over its reservation ------------------------


def test_a_key_that_cannot_be_sent_makes_no_attempt_and_costs_nothing() -> None:
    executor = FakeExecutor(ok(), key_problem="it has a line break")
    tracer = FakeTracer()
    gateway = make(executor, tracer)
    result = gateway.run(REQUEST)
    assert result.outcome is Outcome.BAD_KEY
    assert result.attempts == ()
    assert result.total_cost == 0
    assert executor.calls == []
    assert tracer.begun == []
    assert gateway.budget.committed == 0
    assert result.detail is not None
    assert "Claude key" in result.detail


def test_a_tracing_key_that_cannot_be_sent_makes_no_attempt_either() -> None:
    executor = FakeExecutor(ok())
    tracer = FakeTracer(key_problem="it is empty")
    result = make(executor, tracer).run(REQUEST)
    assert result.outcome is Outcome.BAD_KEY
    assert result.attempts == ()
    assert executor.calls == []
    assert tracer.begun == []
    assert result.detail is not None
    assert "LangSmith key" in result.detail


@pytest.mark.parametrize("attempts", [0, -1, -100])
def test_fewer_than_one_attempt_is_refused_before_any_call(attempts: int) -> None:
    executor = FakeExecutor(ok())
    tracer = FakeTracer()
    gateway = make(executor, tracer)
    with pytest.raises(ValueError, match="at least 1"):
        gateway.run(REQUEST, max_attempts=attempts)
    assert executor.calls == []
    assert tracer.begun == []
    assert gateway.budget.committed == 0


def _first_input_allowance() -> int:
    return estimate_input_tokens(REQUEST.prompt, CheckAnswer)


@pytest.mark.parametrize(
    "usage",
    [
        TokenUsage(100, 20_000),  # more output than was allowed
        TokenUsage(0, 100_000),  # far more output, on a one dollar run
        TokenUsage(0, 20_000, cache_write_1h_tokens=2_000),  # writes plus output over the allowance
    ],
)
def test_a_call_that_cost_more_than_its_reservation_is_discarded_recorded_and_halts(
    usage: TokenUsage,
) -> None:
    assert usage.total_input_tokens <= _first_input_allowance()  # the input check is not the cause
    executor = FakeExecutor(ok(usage=usage), ok())
    tracer = FakeTracer()
    gateway = make(executor, tracer)
    result = gateway.run(REQUEST)
    actual = cost_of(MODEL, usage)
    assert actual is not None
    assert actual > _worst()
    assert result.outcome is Outcome.COST_OVER_ESTIMATE
    assert result.answer is None
    assert result.attempts[0].cost == actual  # the real cost is recorded
    assert gateway.budget.spent == actual
    assert len(tracer.traces) == 1
    again = gateway.run(REQUEST)
    assert again.outcome is Outcome.HALTED
    assert len(executor.calls) == 1


def test_a_call_that_cost_exactly_its_reservation_is_fine() -> None:
    allowance = _first_input_allowance()
    usage = TokenUsage(0, 16_000, cache_write_1h_tokens=allowance)
    assert cost_of(MODEL, usage) == _worst()
    assert make(FakeExecutor(ok(usage=usage))).run(REQUEST).ok


@pytest.mark.parametrize("kind", ["input", "cache_read", "cache_write_5m", "cache_write_1h"])
def test_input_of_any_kind_up_to_the_estimate_stays_within_the_reservation(kind: str) -> None:
    allowance = _first_input_allowance()
    usage = TokenUsage(allowance, 16_000)
    if kind != "input":
        usage = TokenUsage(0, 16_000, **{f"{kind}_tokens": allowance})
    assert cost_of(MODEL, usage) <= _worst()  # type: ignore[operator]
    assert make(FakeExecutor(ok(usage=usage))).run(REQUEST).ok


def test_a_retry_after_date_with_a_huge_offset_is_unusable_not_a_crash() -> None:
    assert retry_delay_seconds("Sun, 29 Nov 2026 12:00:20 +9999999999999999", NOW) is None
    assert retry_delay_seconds("Sun, 29 Nov 9999999999 12:00:20 GMT", NOW) is None


def test_a_zero_cost_is_a_real_price_not_a_missing_one() -> None:
    result = make(FakeExecutor(ok(usage=TokenUsage(0, 0)))).run(REQUEST)
    attempt = result.attempts[0]
    assert attempt.cost == 0
    assert not attempt.cost_is_estimate


def test_ctrl_c_still_finishes_the_trace_and_the_interrupt_goes_on() -> None:
    class Interrupted(FakeExecutor):
        def execute(self, call: object) -> ExecutorResponse:
            raise KeyboardInterrupt

    tracer = FakeTracer()
    with pytest.raises(KeyboardInterrupt):
        make(Interrupted(), tracer).run(REQUEST)
    assert [t.finished for t in tracer.traces] == [1]


# --- the attempt hook (ADR 0047) ----------------------------------------------------------------


class _Seen:
    def __init__(self, fail_on: int | None = None) -> None:
        self.seen: list[tuple[Attempt, object]] = []
        self.fail_on = fail_on

    def __call__(self, attempt: Attempt, answer: object) -> None:
        self.seen.append((attempt, answer))
        if len(self.seen) == self.fail_on:
            raise RuntimeError(SECRET)


def test_the_hook_sees_every_attempt_as_it_ends_with_the_answer_only_when_ok() -> None:
    seen = _Seen()
    result = make(FakeExecutor(err(ErrorKind.SERVER, 500), ok())).run(REQUEST, on_attempt=seen)
    assert result.ok
    assert [a for a, _ in seen.seen] == list(result.attempts)
    assert [answer for _, answer in seen.seen] == [None, result.answer]


def test_the_hook_gets_no_answer_when_the_trace_was_not_sent() -> None:
    seen = _Seen()
    result = make(FakeExecutor(ok()), FakeTracer("send_error")).run(REQUEST, on_attempt=seen)
    assert result.outcome is Outcome.TRACE_FAILED
    assert [answer for _, answer in seen.seen] == [None]


def test_a_hook_that_fails_halts_every_later_call_and_throws_the_answer_away(
    capsys: pytest.CaptureFixture[str],
) -> None:
    executor = FakeExecutor(ok(), ok())
    gateway = make(executor)
    result = gateway.run(REQUEST, on_attempt=_Seen(fail_on=1))
    assert result.outcome is Outcome.HALTED
    assert result.answer is None
    assert result.detail == ATTEMPT_NOT_SAVED
    assert len(result.attempts) == 1  # its spending is still in the result
    assert gateway.run(REQUEST).outcome is Outcome.HALTED  # no more calls, ever
    assert len(executor.calls) == 1
    assert SECRET not in capsys.readouterr().err


def test_a_hook_that_fails_on_the_first_attempt_prevents_the_retry() -> None:
    executor = FakeExecutor(err(ErrorKind.SERVER, 500), ok())
    result = make(executor).run(REQUEST, on_attempt=_Seen(fail_on=1))
    assert result.outcome is Outcome.HALTED
    assert len(executor.calls) == 1


def test_earlier_spending_shrinks_what_this_run_may_spend() -> None:
    worst = _worst()
    gateway = Gateway(
        executor=FakeExecutor(ok()),
        tracer=FakeTracer(),
        budget=Budget(Decimal("1.00"), already_spent=Decimal("1.00") - worst + Decimal("0.000001")),
        model=MODEL,
        effort="medium",
        clock=iter(float(n) for n in range(0, 1000, 2)).__next__,
        sleep=lambda _s: None,
        wall_clock=lambda: NOW,
    )
    assert gateway.run(REQUEST).outcome is Outcome.OVER_BUDGET


# --- a deadline (the scheduled run's, ADR 0052) -------------------------------------------------


def timed(executor: FakeExecutor, *, now: float, deadline: float) -> Gateway:
    gateway = make(executor)
    gateway.clock = lambda: now
    gateway.deadline = deadline
    return gateway


def test_no_attempt_starts_unless_all_of_it_fits_before_the_deadline() -> None:
    needed = REQUEST.timeout_seconds + TRACE_ALLOWANCE_SECONDS
    executor = FakeExecutor(ok())
    late = timed(executor, now=1.0, deadline=needed).run(REQUEST)
    assert late.outcome is Outcome.OUT_OF_TIME
    assert (late.attempts, late.total_cost, executor.calls) == ((), Decimal(0), [])
    assert timed(executor, now=0.0, deadline=needed).run(REQUEST).ok


def test_a_retry_counts_its_wait_against_the_deadline() -> None:
    needed = REQUEST.timeout_seconds + TRACE_ALLOWANCE_SECONDS
    executor = FakeExecutor(err(ErrorKind.SERVER, 500, retry_after="5"), ok())
    result = timed(executor, now=0.0, deadline=needed + 4).run(REQUEST)
    assert result.outcome is Outcome.SERVER_ERROR
    assert result.detail == "no retry: not enough time left"
    assert len(executor.calls) == 1


def test_the_allowance_covers_sending_the_trace() -> None:
    assert TRACE_ALLOWANCE_SECONDS > TRACE_SEND_TIMEOUT_SECONDS
