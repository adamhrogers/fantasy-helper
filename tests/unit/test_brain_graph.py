"""The writer graph (the `baseline` setup): write, check, at most one fresh rewrite, then the
engine-only report if anything is still wrong. No live model call is possible: every executor
here is a fake."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from langsmith import utils as ls_utils

from fantasy_helper.brain import graph as graph_module
from fantasy_helper.brain.bad_drafts import GOOD_DAILY, GOOD_LOCK
from fantasy_helper.brain.briefing import Briefing, brief
from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.draft import (
    candidate_ids,
    draft_prompt,
    made_up_lock_sheet,
    made_up_request,
    made_up_sheet,
    made_up_weekly_sheet,
)
from fantasy_helper.brain.gateway import (
    LEAGUE_TAG_SYNTHETIC,
    AttemptHook,
    BrainRequest,
    ErrorKind,
    Gateway,
    GatewayResult,
)
from fantasy_helper.brain.graph import MAX_TOTAL_ATTEMPTS, WriterAttempt, reuse, run_writer
from fantasy_helper.brain.guardrails import ProblemKind
from fantasy_helper.domain.drafts import ReportDraft
from tests.fake_brain import FakeExecutor, FakeTracer, err, ok

# A bad draft: a typed digit. Its text must never reach the rewrite's prompt.
BAD_TEXT = "Add {p2} for {p3}: Zebrafish 7 more games."
BAD_DAILY: dict[str, Any] = {
    **GOOD_DAILY,
    "items": [{"candidate_id": "m1", "text": BAD_TEXT, "challenge": None, "confidence": "high"}],
}


class _Log:
    """Stands in for the module's logger (structlog caches loggers, so capture_logs can miss)."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, object]]] = []

    def warning(self, event: str, **fields: object) -> None:
        self.events.append(("warning", event, fields))

    def info(self, event: str, **fields: object) -> None:
        self.events.append(("info", event, fields))


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> _Log:
    recorder = _Log()
    monkeypatch.setattr(graph_module, "log", recorder)
    return recorder


def gateway(
    executor: FakeExecutor, tracer: FakeTracer | None = None, limit: str = "1.00"
) -> Gateway:
    return Gateway(
        executor=executor,
        tracer=tracer or FakeTracer(),
        budget=Budget(Decimal(limit)),
        model="claude-sonnet-5-5",
        effort="medium",
        clock=iter(float(n) for n in range(0, 1000, 2)).__next__,
        sleep=lambda _seconds: None,
        wall_clock=lambda: datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC),
    )


def daily() -> Briefing:
    return brief(made_up_sheet())


def write(executor: FakeExecutor, briefing: Briefing | None = None, **kw: Any) -> Any:
    return run_writer(gateway(executor, **kw), briefing or daily(), "run-1", LEAGUE_TAG_SYNTHETIC)


# --- accepted -----------------------------------------------------------------------------------


def test_a_good_draft_is_accepted_filled_and_tagged(log: _Log) -> None:
    executor, tracer = FakeExecutor(ok(GOOD_DAILY)), FakeTracer()
    result = write(executor, tracer=tracer)
    assert result.accepted is not None
    assert not result.fell_back
    assert result.fallback_reasons == ()
    assert result.rewrites == 0
    assert result.attempts == 1
    assert len(executor.calls) == 1
    assert executor.calls[0].schema is ReportDraft
    assert result.accepted.summary == "A single move today, worth 9.5."
    ((_run_id, tags),) = tracer.begun
    assert tags == {
        "run": "run-1",
        "league": LEAGUE_TAG_SYNTHETIC,
        "setup": "baseline",
        "prompt": "writer-draft-2",
    }
    assert [e[:2] for e in log.events] == [("info", "writer_accepted")]


def test_a_rewrite_starts_fresh_from_the_briefing_and_the_problems() -> None:
    executor, tracer = FakeExecutor(ok(BAD_DAILY), ok(GOOD_DAILY)), FakeTracer()
    result = write(executor, tracer=tracer)
    assert result.accepted is not None
    assert result.rewrites == 1
    assert result.attempts == 2
    assert result.rejection_counts == {ProblemKind.DIGIT.value: 1}
    first, second = executor.calls
    assert "rejected" not in first.prompt
    assert "rejected" in second.prompt
    assert "types a digit" in second.prompt.split("rejected", 1)[1]  # the problem list is there
    assert "Zebrafish" not in second.prompt  # the earlier draft is not
    assert daily().model_view_json() in second.prompt
    assert [tags["prompt"] for _id, tags in tracer.begun] == [
        "writer-draft-2",
        "writer-rewrite-2",
    ]


# --- engine-only report -------------------------------------------------------------------------


def test_still_bad_after_one_rewrite_falls_back_with_reasons(log: _Log) -> None:
    executor = FakeExecutor(ok(BAD_DAILY), ok(BAD_DAILY), ok(GOOD_DAILY))
    result = write(executor)
    assert result.fell_back
    assert result.accepted is None
    assert result.rewrites == 1  # never a second rewrite
    assert len(executor.calls) == 2  # the good third answer is never asked for
    assert result.fallback_reasons == ("the draft still failed the guardrails after the rewrite",)
    assert result.rejection_counts == {ProblemKind.DIGIT.value: 2}
    assert result.engine_moves == made_up_sheet().engine_plan
    ((level, event, fields),) = log.events
    assert (level, event) == ("warning", "writer_fallback")
    assert fields["cost"] == str(result.cost)
    assert result.cost > 0
    assert fields["rejections"] == {"digit": 2}
    assert "Zebrafish" not in repr(fields)


def test_the_retry_counts_toward_three_attempts() -> None:
    # write: a temporary error, then a bad draft (2 attempts); the rewrite gets the 1 left
    executor = FakeExecutor(
        err(ErrorKind.SERVER, 529),
        ok(BAD_DAILY),
        err(ErrorKind.SERVER, 529),
        ok(GOOD_DAILY),
    )
    result = write(executor)
    assert result.attempts == MAX_TOTAL_ATTEMPTS == 3
    assert len(executor.calls) == 3  # the rewrite was not retried
    assert result.fell_back
    assert result.fallback_reasons == ("the model call ended: server_error",)


def test_the_rewrite_is_given_only_the_attempts_left() -> None:
    class Spy:
        def __init__(self, inner: Gateway) -> None:
            self.inner = inner
            self.asked: list[int] = []

        def run(
            self,
            request: BrainRequest,
            *,
            max_attempts: int = 2,
            on_attempt: AttemptHook | None = None,
        ) -> GatewayResult:
            self.asked.append(max_attempts)
            return self.inner.run(request, max_attempts=max_attempts, on_attempt=on_attempt)

    clean = Spy(gateway(FakeExecutor(ok(BAD_DAILY), ok(BAD_DAILY))))
    run_writer(clean, daily(), "r", LEAGUE_TAG_SYNTHETIC)
    assert clean.asked == [2, 2]  # the first write used one attempt, so two are left

    retried = Spy(gateway(FakeExecutor(err(ErrorKind.SERVER, 529), ok(BAD_DAILY), ok(BAD_DAILY))))
    result = run_writer(retried, daily(), "r", LEAGUE_TAG_SYNTHETIC)
    assert retried.asked == [2, 1]
    assert result.attempts == 3


def test_a_failed_write_is_not_rewritten() -> None:
    executor = FakeExecutor(ok(GOOD_DAILY, stop="refusal"), ok(GOOD_DAILY))
    result = write(executor)
    assert result.fell_back
    assert result.rewrites == 0
    assert len(executor.calls) == 1
    assert result.fallback_reasons == ("the model call ended: refusal",)


def test_a_spending_stop_falls_back_without_a_call() -> None:
    executor = FakeExecutor(ok(GOOD_DAILY))
    result = write(executor, limit="0.000001")
    assert result.fell_back
    assert executor.calls == []
    assert result.fallback_reasons == ("the model call ended: over_budget",)
    assert result.engine_moves == made_up_sheet().engine_plan


def test_an_error_inside_the_writer_keeps_the_engine_report(log: _Log) -> None:
    class Broken:
        def run(
            self,
            request: BrainRequest,
            *,
            max_attempts: int = 2,
            on_attempt: AttemptHook | None = None,
        ) -> GatewayResult:
            raise RuntimeError("boom")

    lock = brief(made_up_lock_sheet())
    result = run_writer(Broken(), lock, "r", LEAGUE_TAG_SYNTHETIC)
    assert result.fell_back
    assert result.fallback_reasons == ("error in the writer: RuntimeError",)
    assert result.lock_calls == made_up_lock_sheet().lock_choices
    assert result.cost == 0
    assert log.events[0][1] == "writer_fallback"


def test_an_error_after_a_paid_call_still_records_its_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(answer: object, briefing: Briefing) -> Any:
        raise ValueError("guardrail bug")

    monkeypatch.setattr(graph_module, "check", explode)
    executor = FakeExecutor(ok(GOOD_DAILY))
    result = write(executor)
    assert result.fell_back
    assert result.fallback_reasons == ("error in the writer: ValueError",)
    assert len(result.calls) == 1
    assert result.cost > 0
    assert result.engine_moves == made_up_sheet().engine_plan


# --- locks --------------------------------------------------------------------------------------


def test_the_engine_lock_calls_stand_whether_the_draft_is_used_or_not() -> None:
    sheet = made_up_lock_sheet()
    accepted = write(FakeExecutor(ok(GOOD_LOCK)), brief(sheet))
    assert accepted.accepted is not None
    assert accepted.accepted.lock_calls == sheet.lock_choices
    assert accepted.lock_calls == sheet.lock_choices

    # A draft that leaves out one call's item still gets every call, as the engine made it.
    one_item = {**GOOD_LOCK, "items": GOOD_LOCK["items"][:1]}
    partial = write(FakeExecutor(ok(one_item)), brief(sheet))
    assert partial.accepted is not None
    assert partial.accepted.lock_calls == sheet.lock_choices

    reversing = {
        **GOOD_LOCK,
        "items": [
            {
                "candidate_id": "l1",
                "text": "{p1} should wait.",
                "challenge": None,
                "confidence": "high",
            },
        ],
    }
    fell = write(FakeExecutor(ok(reversing), ok(reversing)), brief(sheet))
    assert fell.fell_back
    assert fell.lock_calls == sheet.lock_choices
    assert ProblemKind.LOCK.value in fell.rejection_counts


# --- tracing ------------------------------------------------------------------------------------


def test_the_graph_itself_runs_untraced_but_attempts_are_still_traced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    seen: list[bool] = []

    class Spy(FakeExecutor):
        def execute(self, call):  # type: ignore[no-untyped-def]
            seen.append(bool(ls_utils.tracing_is_enabled()))
            return super().execute(call)

    tracer = FakeTracer()
    write(Spy(ok(BAD_DAILY), ok(GOOD_DAILY)), tracer=tracer)
    assert seen == [False, False]  # the fake trace doesn't turn tracing on; LangGraph's are off
    assert len(tracer.begun) == 2  # but the gateway's attempt tracer ran for each call


# --- the made-up sheets -------------------------------------------------------------------------


def test_the_made_up_request_is_tagged_synthetic_and_asks_for_a_report_draft() -> None:
    request = made_up_request("run-x")
    assert request.league == "synthetic"
    assert request.schema is ReportDraft
    assert request.setup == "baseline"
    assert request.prompt_version == "writer-draft-2"
    assert candidate_ids(made_up_sheet()) == {"m1", "m2", "recap"}


def test_the_prompt_carries_the_briefing_and_every_candidate_id() -> None:
    b = daily()
    prompt = draft_prompt(b).text
    assert b.model_view_json() in prompt
    for cid in ("m1", "m2", "recap"):
        assert cid in prompt


def test_the_made_up_ids_are_obviously_made_up() -> None:
    for sheet in (made_up_sheet(), made_up_lock_sheet(), made_up_weekly_sheet()):
        ids = [sheet.id, sheet.league_id]
        ids += [m.add for m in sheet.moves] + [m.drop for m in sheet.moves]
        assert all(str(i).startswith("00000000-0000-4000-8000-") for i in ids)
        assert all(isinstance(i, uuid.UUID) for i in ids)


# --- the attempt hook and reuse (ADR 0047) ------------------------------------------------------


def _hooked(executor: FakeExecutor, fail_on: int | None = None) -> tuple[Any, list[WriterAttempt]]:
    seen: list[WriterAttempt] = []

    def hook(attempt: WriterAttempt) -> None:
        seen.append(attempt)
        if len(seen) == fail_on:
            raise RuntimeError("the database is down")

    result = run_writer(gateway(executor), daily(), "run-1", LEAGUE_TAG_SYNTHETIC, on_attempt=hook)
    return result, seen


def test_attempts_are_numbered_across_the_retry_and_the_rewrite() -> None:
    executor = FakeExecutor(err(ErrorKind.SERVER, 500), ok(BAD_DAILY), ok(GOOD_DAILY))
    result, seen = _hooked(executor)
    assert result.accepted is not None
    assert [s.number for s in seen] == [1, 2, 3] == list(range(1, MAX_TOTAL_ATTEMPTS + 1))
    assert [s.attempt for s in seen] == [a for c in result.calls for a in c.attempts]
    labels = [s.request.prompt_version for s in seen]
    assert labels[0] == labels[1] != labels[2]
    assert labels[2].startswith("writer-rewrite")


def test_only_a_draft_that_passed_the_guardrails_is_handed_on() -> None:
    result, seen = _hooked(FakeExecutor(ok(BAD_DAILY), ok(GOOD_DAILY)))
    assert seen[0].draft is None  # answered, but failed the guardrails
    assert seen[1].draft == ReportDraft.model_validate(GOOD_DAILY)
    assert result.accepted is not None


def test_a_draft_that_never_passes_is_never_handed_on() -> None:
    result, seen = _hooked(FakeExecutor(ok(BAD_DAILY), ok(BAD_DAILY)))
    assert result.fell_back
    assert [s.draft for s in seen] == [None, None]


def test_a_failed_save_stops_the_calls_and_falls_back_to_the_engine_only_report() -> None:
    executor = FakeExecutor(ok(BAD_DAILY), ok(GOOD_DAILY))
    result, seen = _hooked(executor, fail_on=1)
    assert result.fell_back
    assert result.fallback_reasons == ("the model call ended: halted",)
    assert len(executor.calls) == 1  # no rewrite was sent
    assert len(seen) == 1


def test_a_failed_save_of_a_good_draft_still_throws_it_away() -> None:
    result, _ = _hooked(FakeExecutor(ok(GOOD_DAILY)), fail_on=1)
    assert result.fell_back
    assert result.accepted is None


def test_a_reused_draft_is_checked_again_and_costs_nothing() -> None:
    result = reuse(daily(), ReportDraft.model_validate(GOOD_DAILY))
    assert result.accepted is not None
    assert result.calls == ()
    assert result.cost == 0
    assert result.attempts == 0
    assert result.fallback_reasons == ()


def test_a_reused_draft_that_no_longer_passes_falls_back() -> None:
    result = reuse(daily(), ReportDraft.model_validate(BAD_DAILY))
    assert result.fell_back
    assert result.fallback_reasons == ("the saved draft no longer passes the guardrails",)
    assert result.rejections
    assert result.engine_moves == daily().engine_moves
