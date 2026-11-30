"""The gateway with the real executor and the real LangSmith tracer, against fake servers on
127.0.0.1: one for Claude and one for LangSmith, that accept, reject, drop or hang."""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
import warnings
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from langsmith import Client, traceable, tracing_context
from pydantic import SecretStr

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.gateway import Gateway, Outcome
from fantasy_helper.brain.live import LiveExecutor
from fantasy_helper.config import Settings
from fantasy_helper.observability.tracing import (
    TRACING_QUEUE_SIZE,
    AttemptTrace,
    LangSmithTracer,
)
from tests.fake_servers import (
    LANGSMITH_ERROR_TEXT,
    PROVIDER_ERROR_TEXT,
    FakeClaude,
    FakeLangSmith,
)

CLAUDE_KEY = "sk-fake-claude-key"
LS_KEY = "ls-fake-langsmith-key"
REQUEST = check_request("run-77")


@pytest.fixture
def servers() -> Iterator[tuple[FakeClaude, FakeLangSmith]]:
    claude, ls = FakeClaude(), FakeLangSmith("ok")
    yield claude, ls
    claude.close()
    ls.close()


def settings_for(ls: FakeLangSmith, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Settings that point at the fake. They are passed in directly, not through the environment,
    so tests can also set LANGSMITH_* variables in the environment to prove they are ignored."""
    del monkeypatch
    return Settings.model_validate(
        {
            "LANGSMITH_API_KEY": LS_KEY,
            "LANGSMITH_TRACING": "true",
            "LANGSMITH_PROJECT": "fh-test-project",
            "LANGSMITH_ENDPOINT": ls.url,
        }
    )


def gateway(
    claude: FakeClaude,
    tracer: LangSmithTracer,
    *,
    limit: str = "1.00",
    sleeps: list[float] | None = None,
) -> Gateway:
    return Gateway(
        executor=LiveExecutor(SecretStr(CLAUDE_KEY), base_url=claude.url),
        tracer=tracer,
        budget=Budget(Decimal(limit)),
        model="claude-sonnet-5-5",
        effort="medium",
        sleep=(sleeps if sleeps is not None else []).append,
    )


def post_parts(ls: FakeLangSmith) -> list[dict[str, Any]]:
    """The run records LangSmith was sent (the 'post' part of each multipart request)."""
    found: list[dict[str, Any]] = []
    for request in ls.run_posts():
        body: bytes = request["raw"]
        for match in re.finditer(
            rb'name="post\.([0-9a-f-]{36})"\r\n(?:[^\r\n]+\r\n)*\r\n(\{.*?\})\r\n--', body, re.S
        ):
            found.append(json.loads(match.group(2)))
    return found


def test_a_sent_trace_is_accepted_and_holds_the_model_run(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    result = gateway(claude, LangSmithTracer(settings_for(ls, monkeypatch))).run(REQUEST)
    assert result.ok
    assert result.attempts[0].trace_sent
    root = str(result.attempts[0].run_id)
    posts = post_parts(ls)
    assert len(posts) >= 2  # the root run and the model run
    assert {p["trace_id"] for p in posts} == {root}  # all in the attempt's trace
    assert root in {p["id"] for p in posts}
    assert {p["session_name"] for p in posts} == {"fh-test-project"}
    for tag in ("run:run-77", "league:synthetic", "setup:brain-check", "prompt:check-1"):
        assert tag in posts[0]["tags"], tag
    for request in ls.run_posts():
        assert request["headers"]["x-api-key"] == LS_KEY
        assert CLAUDE_KEY.encode() not in request["raw"]


def test_each_attempt_has_its_own_trace_and_its_own_tags_and_client(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    claude.mode = "status:500"
    sleeps: list[float] = []
    result = gateway(claude, LangSmithTracer(settings_for(ls, monkeypatch)), sleeps=sleeps).run(
        REQUEST
    )
    assert result.outcome is Outcome.SERVER_ERROR
    assert len(result.attempts) == 2
    assert all(a.trace_sent for a in result.attempts)
    ids = {str(a.run_id) for a in result.attempts}
    assert len(ids) == 2
    # A failed call is traced too.
    assert {p["trace_id"] for p in post_parts(ls)} == ids


def test_hostile_langsmith_environment_changes_nothing(
    fresh_langsmith_env: None,  # its cleanup runs before the environment is restored
    servers: tuple[FakeClaude, FakeLangSmith],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claude, ls = servers
    other = FakeLangSmith("ok")
    try:
        settings = settings_for(ls, monkeypatch)
        monkeypatch.setenv("LANGSMITH_TRACING_SAMPLING_RATE", "0")
        monkeypatch.setenv("LANGSMITH_HIDE_INPUTS", "true")
        monkeypatch.setenv("LANGSMITH_HIDE_OUTPUTS", "true")
        monkeypatch.setenv("LANGSMITH_HIDE_METADATA", "true")
        monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
        monkeypatch.setenv("LANGSMITH_TRACING_QUEUE_MAX_SIZE", "1")
        monkeypatch.setenv(
            "LANGSMITH_RUNS_ENDPOINTS", json.dumps([{"api_url": other.url, "api_key": "ls-other"}])
        )
        result = gateway(claude, LangSmithTracer(settings)).run(REQUEST)
        other_requests = list(other.requests)
    finally:
        other.close()
    assert result.ok
    assert other_requests == []
    prompt_seen = any(b"Ada Example" in r["raw"] for r in ls.run_posts())
    assert prompt_seen  # inputs were not hidden


@pytest.mark.parametrize("mode", ["status:400", "status:403", "status:500", "drop"])
def test_a_rejected_trace_discards_the_answer_keeps_the_cost_and_stops_everything(
    mode: str,
    servers: tuple[FakeClaude, FakeLangSmith],
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    claude, ls = servers
    ls.mode = mode
    gw = gateway(claude, LangSmithTracer(settings_for(ls, monkeypatch), send_timeout=10.0))
    result = gw.run(REQUEST)
    assert result.outcome is Outcome.TRACE_FAILED
    assert result.answer is None
    attempt = result.attempts[0]
    assert attempt.outcome is Outcome.OK
    assert not attempt.trace_sent
    assert attempt.trace_problem == "send_error"
    assert attempt.cost > 0
    assert result.total_cost == attempt.cost
    assert gw.run(REQUEST).outcome is Outcome.HALTED
    assert len(claude.requests) == 1
    seen = capfd.readouterr()
    for text in (LANGSMITH_ERROR_TEXT, PROVIDER_ERROR_TEXT, LS_KEY, CLAUDE_KEY, "Ada Example"):
        assert text not in seen.out, text
        assert text not in seen.err, text


def test_a_hung_trace_send_times_out_and_discards_the_answer(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    ls.mode = "hang"
    gw = gateway(claude, LangSmithTracer(settings_for(ls, monkeypatch), send_timeout=1.0))
    started = time.monotonic()
    result = gw.run(REQUEST)
    assert time.monotonic() - started < 8
    assert result.outcome is Outcome.TRACE_FAILED
    assert result.answer is None
    assert result.attempts[0].trace_problem == "timeout"
    assert result.total_cost > 0


def test_a_failed_trace_stops_the_retry_and_keeps_the_original_outcome(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    claude.mode = "status:500"
    ls.mode = "status:500"
    result = gateway(claude, LangSmithTracer(settings_for(ls, monkeypatch))).run(REQUEST)
    assert result.outcome is Outcome.TRACE_FAILED
    assert len(result.attempts) == 1
    assert result.attempts[0].outcome is Outcome.SERVER_ERROR
    assert len(claude.requests) == 1


def test_one_attempts_trace_error_is_not_blamed_on_another(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    claude.mode = "status:500"
    tracer = LangSmithTracer(settings_for(ls, monkeypatch))
    real_begin = tracer.begin
    begun: list[AttemptTrace] = []

    def begin(run_id: uuid.UUID, tags: dict[str, str]) -> AttemptTrace:
        if begun:
            ls.mode = "status:500"  # the second attempt's sends are rejected, the first's weren't
        trace = real_begin(run_id, tags)
        begun.append(trace)
        return trace

    tracer.begin = begin  # type: ignore[method-assign]
    result = gateway(claude, tracer).run(REQUEST)
    assert [a.trace_sent for a in result.attempts] == [True, False]
    assert result.outcome is Outcome.TRACE_FAILED


def test_a_trace_with_no_model_run_is_not_counted_as_sent(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app made a run id, but no run reached the queue: that proves nothing was sent."""
    _, ls = servers
    trace = LangSmithTracer(settings_for(ls, monkeypatch), send_timeout=1.0).begin(uuid.uuid4(), {})
    trace.call(lambda: None)
    assert trace.finish() == "incomplete"


def test_a_trace_with_a_root_run_but_no_model_run_is_not_counted_as_sent(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The root run is posted, finished and accepted, but the model never ran under it."""
    _, ls = servers
    trace = LangSmithTracer(settings_for(ls, monkeypatch), send_timeout=5.0).begin(uuid.uuid4(), {})

    @traceable(name="fh.model_call", run_type="chain")
    def root_only() -> int:
        return 1

    trace.call(lambda: root_only(langsmith_extra={"run_id": trace.run_id}))
    assert trace.finish() == "incomplete"


def test_a_full_queue_that_drops_a_run_is_noticed(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    tracer = LangSmithTracer(settings_for(ls, monkeypatch), send_timeout=2.0)
    real_begin = tracer.begin

    def begin(run_id: uuid.UUID, tags: dict[str, str]) -> AttemptTrace:
        trace = real_begin(run_id, tags)
        full = queue.Full

        def refuse(item: Any) -> None:
            raise full

        assert trace._client.tracing_queue is not None
        trace._client.tracing_queue.put_nowait = refuse  # type: ignore[method-assign]
        return trace

    tracer.begin = begin  # type: ignore[method-assign]
    result = gateway(claude, tracer).run(REQUEST)
    assert result.outcome is Outcome.TRACE_FAILED
    assert result.attempts[0].trace_problem == "dropped"


def test_third_party_logs_stay_quiet(
    servers: tuple[FakeClaude, FakeLangSmith],
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    claude, ls = servers
    claude.mode = "status:500"
    ls.mode = "status:500"
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    gateway(claude, LangSmithTracer(settings_for(ls, monkeypatch))).run(REQUEST)
    seen = capfd.readouterr()
    assert PROVIDER_ERROR_TEXT not in seen.out + seen.err + caplog.text
    assert LANGSMITH_ERROR_TEXT not in seen.out + seen.err + caplog.text
    assert "Ada Example" not in seen.out + seen.err + caplog.text
    assert not [
        r
        for r in caplog.records
        if r.name.split(".")[0] in {"langsmith", "anthropic"} and r.levelno >= 10 and r.exc_info
    ]


def test_conflicting_langsmith_environment_means_no_call(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    """LangSmith's own client refuses to start when both are set. That is a clear stop, and the
    model is never called."""
    claude, ls = servers
    monkeypatch.setenv("LANGSMITH_ENDPOINT", ls.url)
    monkeypatch.setenv(
        "LANGSMITH_RUNS_ENDPOINTS", json.dumps([{"api_url": ls.url, "api_key": "k"}])
    )
    result = gateway(claude, LangSmithTracer(settings_for(ls, monkeypatch))).run(REQUEST)
    assert result.outcome is Outcome.NO_TRACING
    assert claude.requests == []


# --- redirects, conflicts and fallbacks: what LangSmith answered is what counts ------------------


@pytest.fixture
def fresh_langsmith_env() -> Iterator[None]:
    """LangSmith reads its environment settings through a cache. Clear it, so a test that sets
    one really exercises it, in any order, and does not leave it behind."""
    from langsmith.utils import get_env_var

    get_env_var.cache_clear()  # type: ignore[attr-defined]
    yield
    get_env_var.cache_clear()  # type: ignore[attr-defined]


def run_gateway(
    claude: FakeClaude, ls: FakeLangSmith, monkeypatch: pytest.MonkeyPatch, **kwargs: Any
) -> Any:
    tracer = LangSmithTracer(settings_for(ls, monkeypatch), **kwargs)
    return gateway(claude, tracer).run(REQUEST)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_a_failed_send_and_the_second_host_gets_nothing(
    status: int, servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    second = FakeLangSmith("ok")
    try:
        ls.mode = f"redirect:{status}"
        ls.location = f"{second.url}/runs/multipart"
        result = run_gateway(claude, ls, monkeypatch, send_timeout=5.0)
        second_requests = list(second.requests)
    finally:
        second.close()
    assert result.outcome is Outcome.TRACE_FAILED
    assert result.attempts[0].trace_problem == "send_error"
    assert second_requests == []  # neither the trace nor the LangSmith key went anywhere else


def test_a_409_on_the_only_send_is_a_failed_send(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    ls.path_status = {"/runs/multipart": 409, "/runs/batch": 409}
    result = run_gateway(claude, ls, monkeypatch, send_timeout=5.0)
    assert result.outcome is Outcome.TRACE_FAILED
    assert result.attempts[0].trace_problem == "send_error"
    assert not result.attempts[0].trace_sent


def test_a_404_on_multipart_that_batch_then_accepts_counts_as_sent(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    ls.path_status = {"/runs/multipart": 404}
    result = run_gateway(claude, ls, monkeypatch, send_timeout=5.0)
    assert result.ok
    assert result.attempts[0].trace_sent
    paths = [r["path"].split("?")[0] for r in ls.run_posts()]
    assert "/runs/multipart" in paths  # it was tried first
    assert "/runs/batch" in paths  # and the same runs went here


def test_a_404_on_multipart_and_on_batch_is_a_failed_send(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    ls.path_status = {"/runs/multipart": 404, "/runs/batch": 404}
    result = run_gateway(claude, ls, monkeypatch, send_timeout=5.0)
    assert result.outcome is Outcome.TRACE_FAILED
    assert result.attempts[0].trace_problem == "send_error"


def test_the_attempts_client_uses_the_attempts_own_session_and_nothing_from_the_environment(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ls = servers
    trace = LangSmithTracer(settings_for(ls, monkeypatch)).begin(uuid.uuid4(), {})
    assert trace._client.session is trace._session
    assert trace._session.trust_env is False
    trace.finish()


def test_run_delivery_never_uses_the_generated_api_client(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    """That client has its own HTTP stack (and would not follow our session's rules). Runs go
    only through the session; this fails if a run send ever starts using it."""
    claude, ls = servers

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the generated API client was used")

    monkeypatch.setattr(Client, "_get_langsmith_api", forbidden)
    monkeypatch.setattr(Client, "_get_langsmith_api_sync", forbidden)
    result = run_gateway(claude, ls, monkeypatch, send_timeout=5.0)
    assert result.ok
    assert result.attempts[0].trace_sent


# --- the check reads "nothing is still waiting" first --------------------------------------------


def test_an_error_recorded_just_before_the_task_is_marked_done_is_still_seen(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker calls the error callback and only then marks the task done. Force exactly that
    to happen between the two reads: the error shows up as the queue reads empty."""
    claude, ls = servers
    trace = LangSmithTracer(settings_for(ls, monkeypatch), send_timeout=5.0).begin(uuid.uuid4(), {})
    executor = LiveExecutor(SecretStr(CLAUDE_KEY), base_url=claude.url)
    trace.call(lambda: executor.execute(model_call(trace.run_id)))
    real_queue = trace._client.tracing_queue
    assert real_queue is not None

    inner = real_queue

    class Racing:
        @property
        def unfinished_tasks(self) -> int:
            if sys._getframe(1).f_code.co_name != "_check_delivery":
                return int(inner.unfinished_tasks)  # the client's own flush reads it too
            trace._on_error(RuntimeError("late"))  # the callback ...
            return 0  # ... and then the task is done

        def __getattr__(self, name: str) -> Any:
            return getattr(real_queue, name)

    trace._client.tracing_queue = Racing()  # type: ignore[assignment]
    assert trace.finish() == "send_error"


def model_call(run_id: uuid.UUID) -> Any:
    from fantasy_helper.brain.gateway import ModelCall

    return ModelCall(
        "claude-sonnet-5-5", "medium", 16_000, 30.0, REQUEST.prompt, REQUEST.schema, run_id
    )


# --- every run must be started and finished, and the model run must exist ------------------------


@pytest.mark.parametrize("which", ["create_run", "update_run"])
def test_a_failure_for_the_model_run_alone_means_the_trace_was_not_sent(
    which: str,
    servers: tuple[FakeClaude, FakeLangSmith],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claude, ls = servers
    root: list[str] = []
    real_create = Client.create_run
    real_update = Client.update_run

    def create(self: Client, name: str, inputs: dict[str, Any], run_type: Any, **kw: Any) -> None:
        if which == "create_run" and run_type == "llm":
            raise RuntimeError("model run could not be created")
        real_create(self, name, inputs, run_type, **kw)

    def update(self: Client, run_id: Any, **kw: Any) -> None:
        if which == "update_run" and str(run_id) != root[0]:
            raise RuntimeError("model run could not be finished")
        real_update(self, run_id, **kw)

    monkeypatch.setattr(Client, "create_run", create)
    monkeypatch.setattr(Client, "update_run", update)
    tracer = LangSmithTracer(settings_for(ls, monkeypatch), send_timeout=5.0)
    real_begin = tracer.begin

    def begin(run_id: uuid.UUID, tags: dict[str, str]) -> AttemptTrace:
        root.append(str(run_id))
        return real_begin(run_id, tags)

    tracer.begin = begin  # type: ignore[method-assign]
    result = gateway(claude, tracer).run(REQUEST)
    assert result.outcome is Outcome.TRACE_FAILED
    assert result.attempts[0].trace_problem in {"send_error", "incomplete"}
    assert not result.attempts[0].trace_sent


# --- an outer trace with another client can neither take nor adopt this attempt's runs ----------


def _outer_client(other: FakeLangSmith) -> Client:
    return Client(api_key="ls-other-key", api_url=other.url, auto_batch_tracing=False)


def test_an_outer_traceable_with_another_client_gets_none_of_the_attempts_runs(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, ls = servers
    other = FakeLangSmith("ok")
    try:
        outer_client = _outer_client(other)

        results: list[Any] = []

        @traceable(name="outer.fn", client=outer_client)
        def outer() -> None:  # returns nothing: the outer trace must not hold our ids by itself
            results.append(run_gateway(claude, ls, monkeypatch, send_timeout=5.0))

        with tracing_context(enabled=True, client=outer_client):
            outer()
        result = results[0]
        outer_client.flush()
        outer_bodies = b"".join(r["raw"] for r in other.requests)
    finally:
        other.close()
    assert result.ok
    assert result.attempts[0].trace_sent
    assert b"outer.fn" in outer_bodies  # the outer trace was really recorded ...
    assert b"fh.model_call" not in outer_bodies  # ... and holds none of this attempt's runs
    assert str(result.attempts[0].run_id).encode() not in outer_bodies
    posts = post_parts(ls)
    assert {p["trace_id"] for p in posts} == {str(result.attempts[0].run_id)}  # a trace of its own
    assert any(p["run_type"] == "llm" for p in posts)


def test_the_traced_scope_itself_refuses_an_outer_parent(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even without the fresh context, `parent=False` keeps an outer run from becoming the
    parent of this attempt's runs."""
    claude, ls = servers
    other = FakeLangSmith("ok")
    try:
        outer_client = _outer_client(other)
        trace = LangSmithTracer(settings_for(ls, monkeypatch), send_timeout=5.0).begin(
            uuid.uuid4(), {}
        )
        executor = LiveExecutor(SecretStr(CLAUDE_KEY), base_url=claude.url)

        @traceable(name="outer.fn", client=outer_client)
        def outer() -> None:
            trace._traced(lambda: executor.execute(model_call(trace.run_id)))

        with tracing_context(enabled=True, client=outer_client):
            outer()
        outer_client.flush()
        outer_bodies = b"".join(r["raw"] for r in other.requests)
    finally:
        other.close()
    assert b"fh.model_call" not in outer_bodies
    assert trace.finish() is None
    assert {p["trace_id"] for p in post_parts(ls)} == {str(trace.run_id)}


def test_an_outer_langchain_run_with_another_client_gets_none_of_the_attempts_runs(
    servers: tuple[FakeClaude, FakeLangSmith], monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain_core.runnables import RunnableLambda
    from langchain_core.tracers.langchain import LangChainTracer

    claude, ls = servers
    other = FakeLangSmith("ok")
    try:
        outer_client = _outer_client(other)
        results: list[Any] = []
        chain: RunnableLambda[None, None] = RunnableLambda(
            lambda _: results.append(run_gateway(claude, ls, monkeypatch, send_timeout=5.0))
        )
        chain.invoke(
            None, config={"callbacks": [LangChainTracer(client=outer_client, project_name="outer")]}
        )
        result = results[0]
        outer_client.flush()
        outer_bodies = b"".join(r["raw"] for r in other.requests)
    finally:
        other.close()
    assert result.ok
    assert result.attempts[0].trace_sent
    assert b"RunnableLambda" in outer_bodies
    assert b"fh.model_call" not in outer_bodies
    assert str(result.attempts[0].run_id).encode() not in outer_bodies
    assert {p["trace_id"] for p in post_parts(ls)} == {str(result.attempts[0].run_id)}


# --- environment settings that could change where traces go or what is kept ----------------------


def test_the_queue_size_is_ours_whatever_the_environment_says(
    servers: tuple[FakeClaude, FakeLangSmith],
    monkeypatch: pytest.MonkeyPatch,
    fresh_langsmith_env: None,
) -> None:
    _, ls = servers
    monkeypatch.setenv("LANGSMITH_TRACING_QUEUE_MAX_SIZE", "1")
    trace = LangSmithTracer(settings_for(ls, monkeypatch)).begin(uuid.uuid4(), {})
    assert trace._client.tracing_queue is not None
    assert trace._client.tracing_queue.maxsize == TRACING_QUEUE_SIZE
    trace.finish()


def test_a_workspace_setting_adds_no_tenant_header(
    servers: tuple[FakeClaude, FakeLangSmith],
    monkeypatch: pytest.MonkeyPatch,
    fresh_langsmith_env: None,
) -> None:
    claude, ls = servers
    monkeypatch.setenv("LANGSMITH_WORKSPACE_ID", "workspace-from-environment")
    result = run_gateway(claude, ls, monkeypatch, send_timeout=5.0)
    assert result.ok
    assert ls.requests
    for request in ls.requests:
        assert "x-tenant-id" not in request["headers"]
        assert "workspace-from-environment" not in json.dumps(request["headers"])


def test_a_rejected_trace_is_never_saved_to_disk(
    servers: tuple[FakeClaude, FakeLangSmith],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    fresh_langsmith_env: None,
) -> None:
    claude, ls = servers
    folder = tmp_path / "failed-traces"
    folder.mkdir()
    monkeypatch.setenv("LANGSMITH_FAILED_TRACES_DIR", str(folder))
    ls.mode = "status:400"
    result = run_gateway(claude, ls, monkeypatch, send_timeout=5.0)
    assert result.outcome is Outcome.TRACE_FAILED
    assert list(folder.iterdir()) == []


def test_the_clients_threads_are_daemons_whatever_the_environment_says(
    servers: tuple[FakeClaude, FakeLangSmith],
    monkeypatch: pytest.MonkeyPatch,
    fresh_langsmith_env: None,
) -> None:
    _, ls = servers
    monkeypatch.setenv("LANGSMITH_USE_DAEMON", "false")
    before = set(threading.enumerate())
    trace = LangSmithTracer(settings_for(ls, monkeypatch)).begin(uuid.uuid4(), {})
    started = [t for t in threading.enumerate() if t not in before]
    assert started
    assert all(t.daemon for t in started)
    trace.finish()


_HUNG_SEND_SCRIPT = """
import sys, time
from decimal import Decimal
from pydantic import SecretStr
from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.brain.live import LiveExecutor
from fantasy_helper.config import Settings
from fantasy_helper.observability.tracing import LangSmithTracer
from tests.fake_servers import FakeClaude, FakeLangSmith

claude, ls = FakeClaude(), FakeLangSmith("hang")
settings = Settings.model_validate({
    "LANGSMITH_API_KEY": "ls-fake-langsmith-key", "LANGSMITH_TRACING": "true",
    "LANGSMITH_PROJECT": "fh-test-project", "LANGSMITH_ENDPOINT": ls.url,
})
gw = Gateway(
    executor=LiveExecutor(SecretStr("sk-fake-claude-key"), base_url=claude.url),
    tracer=LangSmithTracer(settings, send_timeout=1.0),
    budget=Budget(Decimal("1.00")), model="claude-sonnet-5-5", effort="medium",
)
result = gw.run(check_request("run-1"))
print("DONE", result.outcome.value, flush=True)
"""


def test_a_hung_trace_send_does_not_keep_the_process_open(tmp_path: Any) -> None:
    """A separate process (so its exit can be timed): after the verdict, it leaves at once instead
    of waiting for the stuck send. Only fake keys and servers on 127.0.0.1 are involved."""
    root = Path(__file__).resolve().parents[2]
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": f"{root}:{root / 'src'}"}
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _HUNG_SEND_SCRIPT],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert proc.stdout is not None
    line = ""
    for line in proc.stdout:  # (log lines come first)
        if line.startswith("DONE"):
            break
    said = time.monotonic()
    try:
        proc.wait(timeout=30)
    finally:
        proc.kill()
    assert line.strip() == "DONE trace_failed"
    assert time.monotonic() - said < 6, "the process stayed open for the stuck send"


_LATE_REPLY_SCRIPT = """
import sys, time, threading
from decimal import Decimal
from pydantic import SecretStr
from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.brain.live import LiveExecutor
from fantasy_helper.config import Settings
from fantasy_helper.observability.tracing import LangSmithTracer
from tests.fake_servers import FakeClaude, FakeLangSmith


class Late(FakeLangSmith):
    replies = 0

    def respond(self, path):
        status, payload, extra = super().respond(path)
        if path.startswith("/runs"):
            time.sleep(2.5)
            Late.replies += 1
        return status, payload, extra


claude, ls = FakeClaude(), Late("status:400")
settings = Settings.model_validate({
    "LANGSMITH_API_KEY": "ls-fake-langsmith-key", "LANGSMITH_TRACING": "true",
    "LANGSMITH_PROJECT": "fh-test-project", "LANGSMITH_ENDPOINT": ls.url,
})
gw = Gateway(
    executor=LiveExecutor(SecretStr("sk-fake-claude-key"), base_url=claude.url),
    tracer=LangSmithTracer(settings, send_timeout=1.0),
    budget=Budget(Decimal("1.00")), model="claude-sonnet-5-5", effort="medium",
)
result = gw.run(check_request("run-1"))
print("DONE", result.outcome.value, flush=True)
deadline = time.monotonic() + 20
while Late.replies == 0 and time.monotonic() < deadline:  # the server's late 400 goes out
    time.sleep(0.1)
time.sleep(3)  # and the client has read it and handled it
print("LATE-REPLY-SENT" if Late.replies else "NO-LATE-REPLY", flush=True)
"""


def run_script(script: str, tmp_path: Any, *, timeout: float = 90) -> tuple[str, str]:
    """Run a script in a separate Python with its own warning and logging defaults, and real
    stdout and stderr. Only fake keys and servers on 127.0.0.1 are involved."""
    root = Path(__file__).resolve().parents[2]
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": f"{root}:{root / 'src'}"}
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    return done.stdout, done.stderr


def test_a_late_rejection_after_the_run_returned_prints_nothing(tmp_path: Any) -> None:
    """The send gives up after one second; the server's 400 comes after two and a half. The
    client's thread handles it long after `run()` returned, and nothing may be logged."""
    out, err = run_script(_LATE_REPLY_SCRIPT, tmp_path)
    assert "DONE trace_failed" in out
    assert "LATE-REPLY-SENT" in out
    for text in (LANGSMITH_ERROR_TEXT, "ls-fake-langsmith-key", "400"):
        assert text not in err, text
    assert err.strip() == ""
    assert LANGSMITH_ERROR_TEXT not in out


def test_muting_is_safe_to_repeat_overlap_and_run_from_many_threads() -> None:
    import logging

    from fantasy_helper.observability.tracing import mute_third_party_output

    names = ("langsmith", "langsmith.client", "httpx", "urllib3")
    threads = [threading.Thread(target=mute_third_party_output) for _ in range(8)]
    for thread in threads:
        thread.start()
    mute_third_party_output()
    for thread in threads:
        thread.join()
    mute_third_party_output()  # a call that ends does not undo another
    for name in names:
        assert not logging.getLogger(name).isEnabledFor(logging.CRITICAL), name
    warns = [
        f for f in warnings.filters if f[1] is not None and "Pydantic serializer" in f[1].pattern
    ]
    assert len(warns) == 1  # never added twice


_SERIALIZER_WARNING_SCRIPT = """
import json, sys, time
from decimal import Decimal
from pydantic import SecretStr
from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import check_request
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.brain.live import LiveExecutor
from fantasy_helper.config import Settings
from fantasy_helper.observability.tracing import LangSmithTracer
from tests.fake_servers import FakeClaude, FakeLangSmith, claude_body

S = "ANSWER-SECRET"
GOOD = '{"player": "Ada Example", "reason": "most points"}'
USAGE = {"input_tokens": 100, "output_tokens": 20}
CASES = {
    "unknown_block": claude_body(blocks=[
        {"type": "text", "text": GOOD}, {"type": "future_block", "payload": S}]),
    "text_as_list": claude_body(blocks=[{"type": "text", "text": [S]}]),
    "bad_server_tool_use": claude_body(usage={**USAGE, "server_tool_use": S}),
    "bad_output_tokens_details": claude_body(usage={**USAGE, "output_tokens_details": S}),
}
ls = FakeLangSmith("ok")
settings = Settings.model_validate({
    "LANGSMITH_API_KEY": "ls-fake-langsmith-key", "LANGSMITH_TRACING": "true",
    "LANGSMITH_PROJECT": "fh-test-project", "LANGSMITH_ENDPOINT": ls.url,
})
for name, body in CASES.items():
    claude = FakeClaude(body=body)
    gw = Gateway(
        executor=LiveExecutor(SecretStr("sk-fake-claude-key"), base_url=claude.url),
        tracer=LangSmithTracer(settings, send_timeout=10.0),
        budget=Budget(Decimal("1.00")), model="claude-sonnet-5-5", effort="medium",
    )
    result = gw.run(check_request("run-1"))
    print("CASE", name, result.outcome.value, result.attempts[0].trace_sent, flush=True)
    claude.close()
"""


def test_no_third_party_warning_prints_the_answer_whatever_the_reply_holds(tmp_path: Any) -> None:
    """Through the real gateway and LangChain, in a separate Python with the default warning
    filters: Pydantic's serializer warning (which quotes the values it could not serialize) must
    reach neither stdout nor stderr, and the outcomes are what they were."""
    out, err = run_script(_SERIALIZER_WARNING_SCRIPT, tmp_path)
    assert "ANSWER-SECRET" not in out
    assert "ANSWER-SECRET" not in err
    assert "Pydantic serializer" not in out + err
    assert err.strip() == ""
    cases = [line.split() for line in out.splitlines() if line.startswith("CASE ")]
    assert cases == [
        ["CASE", "unknown_block", "ok", "True"],
        ["CASE", "text_as_list", "invalid_output", "True"],
        ["CASE", "bad_server_tool_use", "ok", "True"],
        ["CASE", "bad_output_tokens_details", "ok", "True"],
    ]


# --- a key that can't be sent is caught first, and nothing prints it -----------------------------


@pytest.mark.parametrize("which", ["claude", "langsmith"])
def test_a_key_with_a_line_break_makes_no_request_and_appears_nowhere(
    which: str,
    servers: tuple[FakeClaude, FakeLangSmith],
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    claude, ls = servers
    secret = "sk-SECRET-KEY-TEXT"  # noqa: S105
    settings = Settings.model_validate(
        {
            "LANGSMITH_API_KEY": f"{secret}\n" if which == "langsmith" else LS_KEY,
            "LANGSMITH_TRACING": "true",
            "LANGSMITH_PROJECT": "fh-test-project",
            "LANGSMITH_ENDPOINT": ls.url,
        }
    )
    del monkeypatch
    key = f"{secret}\n" if which == "claude" else CLAUDE_KEY
    gw = Gateway(
        executor=LiveExecutor(SecretStr(key), base_url=claude.url),
        tracer=LangSmithTracer(settings),
        budget=Budget(Decimal("1.00")),
        model="claude-sonnet-5-5",
        effort="medium",
    )
    result = gw.run(REQUEST)
    assert result.outcome is Outcome.BAD_KEY
    assert result.attempts == ()
    assert result.total_cost == 0
    assert claude.requests == []
    assert ls.requests == []
    seen = capfd.readouterr()
    for text in (seen.out, seen.err, caplog.text, repr(result)):
        assert secret not in text
