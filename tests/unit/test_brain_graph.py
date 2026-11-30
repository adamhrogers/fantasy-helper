"""The `baseline` graph: one gateway call, then a shape check. No live model call is possible."""

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from langsmith import utils as ls_utils

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.draft import (
    PROMPT_VERSION,
    SETUP,
    candidate_ids,
    draft_prompt,
    made_up_request,
    made_up_sheet,
)
from fantasy_helper.brain.gateway import LEAGUE_TAG_SYNTHETIC, ErrorKind, Gateway
from fantasy_helper.brain.graph import run_baseline
from fantasy_helper.domain.drafts import Confidence, DraftItem, ReportDraft
from tests.fake_brain import FakeExecutor, FakeTracer, err, ok

GOOD = ReportDraft(
    summary="Two adds are worth it.",
    items=(
        DraftItem(candidate_id="m1", text="Add Dee.", confidence=Confidence.HIGH),
        DraftItem(
            candidate_id="m2",
            text="Then Eve.",
            challenge="Only one game.",
            confidence=Confidence.LOW,
        ),
    ),
)


def gateway(executor: FakeExecutor, tracer: FakeTracer | None = None) -> Gateway:
    return Gateway(
        executor=executor,
        tracer=tracer or FakeTracer(),
        budget=Budget(Decimal("1.00")),
        model="claude-sonnet-5-5",
        effort="medium",
        clock=iter(float(n) for n in range(0, 1000, 2)).__next__,
        sleep=lambda _seconds: None,
        wall_clock=lambda: datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC),
    )


def known() -> frozenset[str]:
    return candidate_ids(made_up_sheet())


def test_a_good_answer_comes_back_measured_and_tagged() -> None:
    executor, tracer = FakeExecutor(ok(GOOD.model_dump(mode="json"))), FakeTracer()
    outcome = run_baseline(gateway(executor, tracer), made_up_request("run-1"), known())
    assert outcome.result.ok
    assert outcome.draft == GOOD
    assert outcome.problems == ()
    assert len(executor.calls) == 1
    assert executor.calls[0].schema is ReportDraft
    ((_run_id, tags),) = tracer.begun
    assert tags == {
        "run": "run-1",
        "league": LEAGUE_TAG_SYNTHETIC,
        "setup": SETUP,
        "prompt": PROMPT_VERSION,
    }
    assert LEAGUE_TAG_SYNTHETIC == "synthetic"


def test_every_attempt_is_traced_with_the_same_tags() -> None:
    executor = FakeExecutor(err(ErrorKind.SERVER, 529), ok(GOOD.model_dump(mode="json")))
    tracer = FakeTracer()
    outcome = run_baseline(gateway(executor, tracer), made_up_request("run-2"), known())
    assert outcome.result.ok
    assert len(tracer.begun) == 2
    assert {tags["run"] for _id, tags in tracer.begun} == {"run-2"}
    assert len({run_id for run_id, _tags in tracer.begun}) == 2


def test_ids_not_on_the_sheet_and_bad_shapes_are_problems() -> None:
    answer = {
        "summary": "",
        "items": [
            {"candidate_id": "m7", "text": "Add someone.", "confidence": "high"},
            {"candidate_id": "m1", "text": "x" * 500, "confidence": "low"},
        ],
    }
    outcome = run_baseline(gateway(FakeExecutor(ok(answer))), made_up_request("run-3"), known())
    assert outcome.draft is not None
    joined = " | ".join(outcome.problems)
    assert "'m7'" in joined
    assert "isn't on the sheet" in joined
    assert "summary is blank" in joined
    assert "text is over" in joined


def test_a_failed_call_skips_the_measure_step() -> None:
    executor = FakeExecutor(RuntimeError("boom"))
    outcome = run_baseline(gateway(executor), made_up_request("run-4"), known())
    assert not outcome.result.ok
    assert outcome.draft is None
    assert outcome.problems == ()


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
    run_baseline(
        gateway(Spy(ok(GOOD.model_dump(mode="json"))), tracer), made_up_request("r"), known()
    )
    assert seen == [False]  # the fake trace doesn't turn tracing on; LangGraph's own runs are off
    assert len(tracer.begun) == 1  # but the gateway's attempt tracer still ran


# --- the made-up sheet ------------------------------------------------------------------------


def test_the_made_up_request_is_tagged_synthetic_and_asks_for_a_report_draft() -> None:
    request = made_up_request("run-x")
    assert request.league == "synthetic"
    assert request.schema is ReportDraft
    assert request.setup == "baseline"
    assert request.prompt_version == "baseline-draft-1"
    assert known() == {"m1", "m2", "recap"}


def test_the_prompt_carries_the_sheet_and_every_candidate_id() -> None:
    sheet = made_up_sheet()
    prompt = draft_prompt(sheet)
    assert json.dumps(sheet.writer_view(), indent=1, sort_keys=True) in prompt
    for cid in ("m1", "m2", "recap"):
        assert cid in prompt


def test_the_made_up_ids_are_obviously_made_up() -> None:
    sheet = made_up_sheet()
    ids = [sheet.id, sheet.league_id] + [m.add for m in sheet.moves] + [m.drop for m in sheet.moves]
    assert all(str(i).startswith("00000000-0000-4000-8000-") for i in ids)
    assert all(isinstance(i, uuid.UUID) for i in ids)
