"""Fakes for the gateway: an executor and a tracer that do what a test scripts."""

import uuid
from collections.abc import Callable
from typing import TypeVar

from fantasy_helper.brain.gateway import (
    ErrorKind,
    ExecutorError,
    ExecutorResponse,
    ModelCall,
)
from fantasy_helper.brain.pricing import TokenUsage

T = TypeVar("T")

GOOD = {"player": "Ada Example", "reason": "most points"}


def ok(
    parsed: object = GOOD, stop: str | None = "end_turn", usage: TokenUsage | None = None
) -> ExecutorResponse:
    return ExecutorResponse(
        stop_reason=stop,
        usage=usage if usage is not None else TokenUsage(100, 20),
        parsed=parsed,
    )


class FakeExecutor:
    def __init__(self, *script: ExecutorResponse | Exception, key_problem: str | None = None):
        self.script = list(script)
        self.calls: list[ModelCall] = []
        self.problem = key_problem

    def key_problem(self) -> str | None:
        return self.problem

    def execute(self, call: ModelCall) -> ExecutorResponse:
        self.calls.append(call)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeTrace:
    def __init__(self, run_id: uuid.UUID, problem: str | Exception | None) -> None:
        self.run_id = run_id
        self.problem = problem
        self.finished = 0

    def call(self, fn: Callable[[], T]) -> T:
        return fn()

    def finish(self) -> str | None:
        self.finished += 1
        if isinstance(self.problem, Exception):
            raise self.problem
        return self.problem


class FakeTracer:
    def __init__(self, *problems: str | Exception | None, key_problem: str | None = None) -> None:
        self.problems = list(problems)
        self.begun: list[tuple[uuid.UUID, dict[str, str]]] = []
        self.problem = key_problem
        self.traces: list[FakeTrace] = []

    def key_problem(self) -> str | None:
        return self.problem

    def begin(self, run_id: uuid.UUID, tags: dict[str, str]) -> FakeTrace:
        self.begun.append((run_id, tags))
        trace = FakeTrace(run_id, self.problems.pop(0) if self.problems else None)
        self.traces.append(trace)
        return trace


def err(
    kind: ErrorKind, status: int | None = None, retry_after: str | None = None
) -> ExecutorError:
    return ExecutorError(kind, status_code=status, retry_after=retry_after, request_id="req_1")
