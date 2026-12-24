"""LangSmith tracing setup.

LangChain and LangGraph read LangSmith settings from environment variables. `configure_tracing`
copies them from `Settings` into this process's environment (never the parent shell), so every
model call, tool call and agent step is traced with no extra code (spec: Observability).
"""

import asyncio
import contextlib
import contextvars
import logging
import os
import re
import threading
import time
import uuid
import warnings
from collections.abc import Callable
from queue import Full
from typing import Any, ClassVar, TypeVar
from urllib.parse import urlsplit

import requests
from langsmith import Client, traceable, tracing_context
from langsmith.schemas import LangSmithInfo

from fantasy_helper.config import Settings


def configure_tracing(settings: Settings) -> bool:
    """Turn LangSmith tracing on for this process if it is configured. Returns whether it is on."""
    if settings.langsmith_api_key is None or not settings.langsmith_tracing:
        os.environ["LANGSMITH_TRACING"] = "false"
        return False
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_API_KEY"] = settings.langsmith_api_key.get_secret_value()
    os.environ["LANGSMITH_PROJECT"] = settings.langsmith_project
    if settings.langsmith_endpoint:
        os.environ["LANGSMITH_ENDPOINT"] = settings.langsmith_endpoint
    return True


def make_client(settings: Settings) -> Client:
    if settings.langsmith_api_key is None:
        raise ValueError("LANGSMITH_API_KEY is not set")
    return Client(
        api_key=settings.langsmith_api_key.get_secret_value(),
        api_url=settings.langsmith_endpoint,
    )


@traceable(name="fh.smoke_trace", run_type="chain")
def _smoke(check: str) -> dict[str, str]:
    return {"check": check, "status": "ok"}


def send_smoke_trace(settings: Settings, *, wait_seconds: float = 15.0) -> str:
    """Send one trace to LangSmith, wait for it to arrive and return its run id.

    Raises TimeoutError if the run is not readable back within `wait_seconds`.
    """
    client = make_client(settings)
    run_id = uuid.uuid4()
    with tracing_context(
        enabled=True,
        client=client,
        project_name=settings.langsmith_project,
        tags=["smoke", settings.env],
        metadata={"source": "fh doctor"},
    ):
        _smoke("doctor", langsmith_extra={"run_id": run_id})
    client.flush()

    return asyncio.run(
        _wait_until_readable(client, settings.langsmith_project, run_id, wait_seconds)
    )


async def _wait_until_readable(
    client: Client, project: str, run_id: uuid.UUID, wait_seconds: float
) -> str:
    """Reads the run back until LangSmith has it. The lookup needs the project's id, and a new
    project only exists once its first trace arrives, so both are retried."""
    deadline = time.monotonic() + wait_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            project_id = str(client.read_project(project_name=project).id)
            run = await client.runs.retrieve(str(run_id), project_id=project_id, selects=["ID"])
            return str(run.id)
        except Exception as exc:  # the run can take a moment to become readable
            last_error = exc
            await asyncio.sleep(1.5)
    raise TimeoutError(f"trace {run_id} not visible in LangSmith yet") from last_error


# --- Traces the model gateway depends on (ADR 0039) ---------------------------------------------
#
# A trace id made by this app does not prove LangSmith received the trace. `AttemptTrace` uses its
# own client for one attempt (its own HTTP session: no redirects, no environment settings),
# listens for send errors, waits a bounded time, and only says "sent" when it can show every run it
# started was handed over: each one posted and finished, nothing dropped, no error, a 2xx answer to
# a request that carried runs, nothing still waiting. It never reads the trace back.
#
# Pinned on the client, whatever the environment says: the session, the queue size, the workspace
# header, the failed-traces folder (none) and daemon send threads. Third-party logs are muted by
# `mute_third_party_output`, which the gateway calls before its first run.
#
# Limit (ADR 0039): the send threads are daemons, so a hung send never keeps the process open, but
# it can still be in flight when the process ends. The wait is bounded; the send is not cancelled.

TRACE_SEND_TIMEOUT_SECONDS = 15.0
LANGSMITH_DEFAULT_ENDPOINT = "https://api.smith.langchain.com"
TRACING_QUEUE_SIZE = 1000
T = TypeVar("T")

# Libraries whose logs can hold request or provider text. They are muted for the rest of the
# process once the gateway first runs: a trace send that outlives its attempt (ADR 0039) can
# still fail, and log, long after `run()` has returned.
_QUIET_LOGGERS = (
    "langsmith",
    "langchain_core",
    "langchain_anthropic",
    "anthropic",
    "urllib3",
    "requests",
    "httpx",
    "httpx2",
    "httpcore",
    "httpcore2",
)

# Pydantic's serializer warning (pydantic/main.py, `model_dump`) lists the values it could not
# serialize, which can be answer text. LangChain dumps the provider's reply with warnings on
# (langchain_anthropic/chat_models.py), so this one message is silenced, and nothing else.
_SERIALIZER_WARNING = r"Pydantic serializer warnings"
_SERIALIZER_WARNING_MODULE = r"pydantic\.main"
_MUTE_LOCK = threading.Lock()


def mute_third_party_output() -> None:
    """Silences those loggers and that one warning for the rest of the process. Safe to call
    again and from several threads: it only sets levels and adds the filter if it is missing."""
    with _MUTE_LOCK:
        for name in _QUIET_LOGGERS:
            logging.getLogger(name).setLevel(logging.CRITICAL + 1)
        already = any(
            f[1] is not None and f[1].pattern == _SERIALIZER_WARNING and f[0] == "ignore"
            for f in warnings.filters
        )
        if not already:
            warnings.filterwarnings(
                "ignore",
                message=_SERIALIZER_WARNING,
                category=UserWarning,
                module=_SERIALIZER_WARNING_MODULE,
            )


_KEY_CHARACTERS = re.compile(r"[\x21-\x7e]+")


def key_problem_of(key: str) -> str | None:
    """A short reason a key can't go in a header (never the key itself), or None. A key is
    printable ASCII with no spaces: a stray newline or space would break the request and put the
    key in an error message."""
    if not key:
        return "it is empty"
    if not _KEY_CHARACTERS.fullmatch(key):
        return "it has a space, a line break or another character a key can't have"
    return None


def tracing_ready(settings: Settings) -> bool:
    return settings.langsmith_api_key is not None and settings.langsmith_tracing


class _AttemptSession(requests.Session):
    """The one HTTP session of an attempt's client. No settings from the environment (proxy,
    certificates, netrc), no redirects (a redirect would send the trace and the key to a second
    host, or turn into an empty request that "succeeds"). It records what LangSmith answered to
    the requests that carried runs: any redirect or 409 is a failure (the client's own code
    swallows a 409), and delivery needs at least one 2xx."""

    def __init__(self) -> None:
        super().__init__()
        self.trust_env = False
        self.failures: list[str] = []
        self.accepted = 0
        self._lock = threading.Lock()

    def request(self, method: str, url: str | bytes, *args: Any, **kwargs: Any) -> Any:
        kwargs["allow_redirects"] = False
        response = super().request(method, url, *args, **kwargs)
        path = urlsplit(str(url)).path
        carries_runs = method.upper() == "POST" and path.endswith(
            ("/runs/multipart", "/runs/batch")
        )
        status = response.status_code
        with self._lock:
            if 300 <= status < 400:
                self.failures.append("redirected")
            elif status == 409 and carries_runs:
                self.failures.append("conflict")
            elif carries_runs and 200 <= status < 300:
                self.accepted += 1
            # A 404 on /runs/multipart is not a failure by itself: the client then sends the same
            # runs to /runs/batch, and that answer is counted. Any other error status raises in
            # the client and reaches the error callback.
        return response


class _RecordingClient(Client):
    """Records what is queued, which runs were started and finished, and notices when the queue
    is full and drops a run. Settings that read the environment are pinned (see `__setattr__`)."""

    # Values the client would otherwise take from the environment or its own defaults.
    _PINNED: ClassVar[dict[str, Any]] = {
        "_use_daemon_threads": True,  # a hung send can't keep the process open after the verdict
        "_failed_traces_dir": None,  # rejected traces are never saved to disk
        "_workspace_id": None,  # no extra x-tenant-id header
    }

    def __init__(self, **kwargs: Any) -> None:
        self.queued: set[tuple[str, uuid.UUID]] = set()
        self.dropped = False
        self.started: dict[uuid.UUID, tuple[str, str | None]] = {}  # id -> (type, trace id)
        self.finished: set[uuid.UUID] = set()
        self.run_failures: list[str] = []
        super().__init__(**kwargs)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in self._PINNED:
            value = self._PINNED[name]
        super().__setattr__(name, value)

    def create_run(self, name: str, inputs: dict[str, Any], run_type: Any, **kwargs: Any) -> None:
        try:
            super().create_run(name, inputs, run_type, **kwargs)
        except Exception:
            self.run_failures.append("create_run")
            raise
        try:
            run_id = uuid.UUID(str(kwargs["id"]))
        except (KeyError, ValueError):
            self.run_failures.append("create_run")  # a run we can't account for
            return
        trace_id = kwargs.get("trace_id")
        self.started[run_id] = (str(run_type), None if trace_id is None else str(trace_id))

    def update_run(self, run_id: Any, **kwargs: Any) -> None:
        try:
            super().update_run(run_id, **kwargs)
        except Exception:
            self.run_failures.append("update_run")
            raise
        try:
            self.finished.add(uuid.UUID(str(run_id)))
        except ValueError:
            self.run_failures.append("update_run")

    def _put_tracing_queue(self, item: Any) -> None:
        # The parent does the same put but swallows a full queue. Here a full queue is noticed.
        queue = self.tracing_queue
        if queue is None:
            self.dropped = True
            return
        try:
            key = (str(item.item.operation), item.item.id)
        except AttributeError:
            self.dropped = True  # something we can't account for
            return
        try:
            queue.put_nowait(item)
        except Full:
            self.dropped = True
            return
        self.queued.add(key)


class AttemptTrace:
    """The trace of one model attempt, with its own client so a late error from one attempt can
    never be blamed on another."""

    def __init__(
        self,
        settings: Settings,
        run_id: uuid.UUID,
        tags: dict[str, str],
        *,
        send_timeout: float = TRACE_SEND_TIMEOUT_SECONDS,
    ) -> None:
        if settings.langsmith_api_key is None:
            raise ValueError("LANGSMITH_API_KEY is not set")
        self.run_id = run_id
        self._project = settings.langsmith_project
        self._tags = [f"{key}:{value}" for key, value in tags.items()]
        self._send_timeout = send_timeout
        self._key_problem = key_problem_of(settings.langsmith_api_key.get_secret_value())
        self._errors: list[BaseException] = []
        self._lock = threading.Lock()
        self._session = _AttemptSession()
        self._client = _RecordingClient(
            api_key=settings.langsmith_api_key.get_secret_value(),
            api_url=settings.langsmith_endpoint or LANGSMITH_DEFAULT_ENDPOINT,
            session=self._session,
            workspace_id="",
            tracing_error_callback=self._on_error,
            # Environment settings (sampling, hiding, other endpoints) can't change these.
            tracing_sampling_rate=1.0,
            hide_inputs=False,
            hide_outputs=False,
            hide_metadata=False,
            tracing_mode="langsmith",
            info=LangSmithInfo(
                batch_ingest_config={
                    "use_multipart_endpoint": True,
                    "size_limit": 100,
                    "size_limit_bytes": 20 * 1024 * 1024,
                    "scale_up_qsize_trigger": 1000,
                    "scale_up_nthreads_limit": 16,
                    "scale_down_nempty_trigger": 4,
                },
                instance_flags={},
            ),
        )
        # The size comes from the environment (and is cached there): set ours regardless.
        if self._client.tracing_queue is not None:
            self._client.tracing_queue.maxsize = TRACING_QUEUE_SIZE

    def _on_error(self, error: Exception) -> None:
        with self._lock:
            self._errors.append(error)

    def call(self, fn: Callable[[], T]) -> T:
        """Runs `fn` with everything it traces belonging to this attempt, in a fresh empty
        context: an outer traced function or LangChain run (with its own client) can neither take
        this attempt's runs nor become their parent."""
        return contextvars.Context().run(self._traced, fn)

    def _traced(self, fn: Callable[[], T]) -> T:
        with tracing_context(
            enabled=True,
            client=self._client,
            project_name=self._project,
            tags=self._tags,
            parent=False,
            replicas=[],  # LANGSMITH_RUNS_ENDPOINTS can't send copies elsewhere
        ):
            return fn()

    def key_problem(self) -> str | None:
        return self._key_problem

    def finish(self) -> str | None:
        """Wait up to the send timeout. None if the whole trace was delivered, else a reason."""
        try:
            return self._check_delivery()
        finally:
            # Stop its threads without waiting on the network. The verdict is already decided.
            with contextlib.suppress(Exception):
                self._client.close(timeout=0)

    def _check_delivery(self) -> str | None:
        client = self._client
        try:
            client.flush(timeout=self._send_timeout)
        except Exception:
            return "send_error"
        # The worker calls the error callback BEFORE it marks an item done, so "nothing waiting"
        # must be read first: if it says done, every error is already recorded when read below.
        queue = client.tracing_queue
        waiting = queue is None or queue.unfinished_tasks > 0
        with self._lock:
            errored = bool(self._errors)
        if errored or client.run_failures or self._session.failures:
            return "send_error"
        if client.dropped:
            return "dropped"
        if waiting:
            return "timeout"
        if (problem := self._runs_incomplete(client)) is not None:
            return problem
        if self._session.accepted < 1:
            return "not_accepted"  # runs were queued, but LangSmith never said yes to any
        return None

    def _runs_incomplete(self, client: _RecordingClient) -> str | None:
        """None if the root run and at least one model run were started in this attempt's trace,
        and every started run was posted and finished."""
        trace = str(self.run_id)
        if self.run_id not in client.started:
            return "incomplete"
        if not any(
            kind == "llm" and trace_id == trace for kind, trace_id in client.started.values()
        ):
            return "incomplete"
        posted = {run for op, run in client.queued if op == "post"}
        patched = {run for op, run in client.queued if op == "patch"}
        started = set(client.started)
        if not (started <= posted and started <= patched and started <= client.finished):
            return "incomplete"
        return None


class LangSmithTracer:
    """Gives the gateway one `AttemptTrace` per attempt."""

    def key_problem(self) -> str | None:
        if self._settings.langsmith_api_key is None:
            return "it is not set"
        return key_problem_of(self._settings.langsmith_api_key.get_secret_value())

    def __init__(self, settings: Settings, *, send_timeout: float = TRACE_SEND_TIMEOUT_SECONDS):
        self._settings = settings
        self._send_timeout = send_timeout

    def begin(self, run_id: uuid.UUID, tags: dict[str, str]) -> AttemptTrace:
        return AttemptTrace(self._settings, run_id, tags, send_timeout=self._send_timeout)


def untraced[R](fn: Callable[[], R]) -> R:
    """Runs `fn` with tracing off. For wrappers (a LangGraph run) whose own runs would otherwise
    go to LangSmith from the environment, outside the delivery-checked attempt tracer. Each
    gateway attempt still traces: it turns tracing back on in its own fresh context."""
    with tracing_context(enabled=False):
        return fn()
