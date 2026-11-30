"""The only place that creates a Claude client (ADR 0038). A test enforces that.

`LiveExecutor` sends one request through LangChain's `ChatAnthropic` and turns the result, or any
failure, into the gateway's own types. Everything that could change where the request goes or what
it says is set explicitly, so the shell's `ANTHROPIC_*` variables, proxies and header settings
have no effect.
"""

import asyncio
import json
from collections.abc import Callable
from typing import Any, cast

import anthropic
import httpx2
from anthropic._constants import ANTHROPIC_API_VERSION
from langchain_anthropic import ChatAnthropic
from pydantic import SecretStr

from fantasy_helper.brain.gateway import (
    ErrorKind,
    ExecutorError,
    ExecutorResponse,
    ModelCall,
)
from fantasy_helper.brain.pricing import TokenUsage
from fantasy_helper.observability.tracing import key_problem_of

ANTHROPIC_BASE_URL = "https://api.anthropic.com"
USER_AGENT = "fantasy-helper"


class DeadlineTransport(httpx2.BaseTransport):
    """Sends a request on its own event loop and gives the WHOLE exchange one deadline:
    connecting, TLS, headers and the body together (the SDK's own timeout applies to each phase
    separately). It also sends a fixed set of headers with fixed values, so nothing from the
    environment (ANTHROPIC_CUSTOM_HEADERS and the like) reaches the wire, and it turns every
    low-level failure into a clean error with no cause, so no text from it (which could hold the
    key) can travel further.

    Limit: a hung DNS lookup runs in a thread that Python can't stop. The deadline still fires and
    the call returns on time, but that thread keeps the process open until the lookup gives up.
    Calling it from a thread that already runs an event loop is not tested and not promised.
    """

    def __init__(
        self,
        api_key: str,
        deadline_seconds: float,
        on_reply: Callable[[bytes], None] | None = None,
    ) -> None:
        self._api_key = api_key
        self._deadline = deadline_seconds
        self._on_reply = on_reply
        self.unreadable_reply = False  # set when a 200 reply could not be decoded or read

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        wire = self._wire_request(request)
        failure: type[httpx2.TransportError] | None = None
        result: tuple[int, httpx2.Headers, bytes | None] | None = None
        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(
                asyncio.wait_for(self._exchange(wire), timeout=self._deadline)
            )
        except TimeoutError:
            failure = httpx2.ReadTimeout
        except Exception:
            failure = httpx2.ConnectError
        finally:
            # Not `asyncio.run`: that waits for the default executor, which a hung DNS lookup holds.
            loop.close()
        if failure is not None or result is None:
            # Raised outside the except blocks, so nothing is chained to it.
            raise (failure or httpx2.ConnectError)("the request failed", request=request)
        status, headers, body = result
        raw = body if body is not None else b""
        if status == 200:
            try:
                if body is None:
                    raise ValueError
                if self._on_reply is not None:
                    self._on_reply(body)  # the decoded body only; never headers or the request
                raw = _readable_usage(body)
            except (ValueError, RecursionError):
                # A reply that can't be decoded or read is paid for but useless. It is handed on
                # empty (so nothing parses it) and flagged: one attempt, never a retry.
                raw = b""
                self.unreadable_reply = True
        # The body is read in full and decoded once, here (httpx2 undoes any content-encoding the
        # server used despite `identity`): its own length and encoding headers no longer describe
        # it.
        kept = [(k, v) for k, v in headers.items() if k.lower() not in _BODY_HEADERS]
        return httpx2.Response(status, headers=kept, content=raw, request=request)

    def _wire_request(self, request: httpx2.Request) -> httpx2.Request:
        """The request as it goes out: same method, URL and body, a fixed set of headers. The
        SDK's own request keeps its headers (it reads some of its own markers from it)."""
        body = request.read()
        headers = {
            "host": request.url.netloc.decode("ascii"),
            "accept": "application/json",
            "accept-encoding": "identity",
            "content-type": "application/json",
            "content-length": str(len(body)),
            "user-agent": USER_AGENT,
            "anthropic-version": ANTHROPIC_API_VERSION,
            "authorization": f"Bearer {self._api_key}",
        }
        return httpx2.Request(request.method, request.url, headers=headers, content=body)

    async def _exchange(self, request: httpx2.Request) -> tuple[int, httpx2.Headers, bytes | None]:
        transport = httpx2.AsyncHTTPTransport(trust_env=False, retries=0)
        try:
            response = await transport.handle_async_request(request)
            body: bytes | None
            try:
                body = b"".join([chunk async for chunk in response.aiter_bytes()])
            except httpx2.DecodingError:
                body = None  # a body that doesn't match its own content-encoding
            await response.aclose()
            return response.status_code, response.headers, body
        finally:
            await transport.aclose()


_BODY_HEADERS = ("content-length", "content-encoding", "transfer-encoding")


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _readable_usage(raw: bytes) -> bytes:
    """LangChain crashes (and the SDK prints a warning with the values) on a token count that is
    not a number, which would lose a refusal or a stop reason that came with it. So a count that
    can't be read is taken out before they see it: a bad lifetime split of cache writes is
    dropped (the written total stays, and is priced as the dearer kind), and a bad main count
    drops the whole usage (the gateway then charges the full reservation)."""
    try:
        body = json.loads(raw)
    except ValueError:
        return raw
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return raw
    main = (
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    )
    if any(key in usage and usage[key] is not None and not _is_count(usage[key]) for key in main):
        del body["usage"]
    else:
        nested = usage.get("cache_creation")
        if nested is not None and not (
            isinstance(nested, dict) and all(_is_count(v) for v in nested.values())
        ):
            del usage["cache_creation"]
        else:
            return raw
    return json.dumps(body).encode()


def _usage_from(metadata: object) -> TokenUsage | None:
    """The API's own token counts. None if the main ones are missing or unreadable. A broken
    cache split costs nothing else: those tokens are priced as the dearest kind."""
    if not isinstance(metadata, dict):
        return None
    usage = cast(dict[str, Any], metadata.get("usage"))
    if not isinstance(usage, dict):
        return None

    def count(source: dict[str, Any], key: str) -> int | None:
        value = source.get(key)
        return (
            value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
        )

    def optional(key: str) -> int | None:
        return 0 if key not in usage or usage[key] is None else count(usage, key)

    inputs, outputs = count(usage, "input_tokens"), count(usage, "output_tokens")
    reads, written = optional("cache_read_input_tokens"), optional("cache_creation_input_tokens")
    if inputs is None or outputs is None or reads is None or written is None:
        return None  # a count we can't read: the whole usage is unknown
    five = one = 0
    nested = usage.get("cache_creation")
    if isinstance(nested, dict):
        split_five = count(nested, "ephemeral_5m_input_tokens")
        split_one = count(nested, "ephemeral_1h_input_tokens")
        if split_five is not None and split_one is not None:
            five, one = split_five, split_one
    # Writes that aren't split by lifetime (or whose split can't be trusted) are priced as the
    # dearer one. If the split adds up to more than the total, the larger of the two counts.
    one += max(written, five + one) - five - one
    return TokenUsage(
        input_tokens=inputs,
        output_tokens=outputs,
        cache_read_tokens=reads,
        cache_write_5m_tokens=five,
        cache_write_1h_tokens=one,
    )


def _to_error(exc: Exception) -> ExecutorError:
    """Keep the type, status and request id. Never the message."""
    if isinstance(exc, anthropic.APITimeoutError):
        return ExecutorError(ErrorKind.TIMEOUT)
    if isinstance(exc, anthropic.APIConnectionError):
        return ExecutorError(ErrorKind.CONNECTION)
    if isinstance(exc, anthropic.APIStatusError):
        status = exc.status_code
        retry_after = exc.response.headers.get("retry-after")
        kind = (
            ErrorKind.RATE_LIMIT
            if status == 429
            else ErrorKind.SERVER
            if status >= 500
            else ErrorKind.REJECTED
        )
        return ExecutorError(
            kind,
            status_code=status,
            retry_after=retry_after,
            request_id=exc.request_id,
        )
    return ExecutorError(ErrorKind.OTHER)


class LiveExecutor:
    """`on_reply` is for `fh fixtures record --draft`: it gets each 200 reply's decoded body, as
    it came, to be redacted before anything is written."""

    def __init__(
        self,
        api_key: SecretStr,
        *,
        base_url: str = ANTHROPIC_BASE_URL,
        on_reply: Callable[[bytes], None] | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._on_reply = on_reply

    def key_problem(self) -> str | None:
        return key_problem_of(self._api_key.get_secret_value())

    def execute(self, call: ModelCall) -> ExecutorResponse:
        if self.key_problem() is not None:
            raise ExecutorError(ErrorKind.OTHER)  # the gateway checks first; this is the backstop
        transport = DeadlineTransport(
            self._api_key.get_secret_value(), call.timeout_seconds, self._on_reply
        )
        http_client = anthropic.DefaultHttpxClient(
            trust_env=False,  # no proxy, certificate or netrc settings from the environment
            follow_redirects=False,  # a redirect is a failure; the key never goes to a second host
            transport=transport,
        )
        try:
            # Everything is explicit. (Passed by alias, which the type checker can't see.)
            # Effort goes in `output_config`: LangChain's own `effort` option would also add a
            # `thinking` block, which this request must not have.
            settings: dict[str, Any] = {
                "model": call.model,
                "api_key": self._api_key,
                "base_url": self._base_url,
                "output_config": {"effort": call.effort},
                "max_tokens": call.max_tokens,
                "timeout": call.timeout_seconds,
                "max_retries": 0,
                "anthropic_proxy": None,
                "http_client": http_client,
            }
            model = ChatAnthropic(**settings)
            chain = model.with_structured_output(
                call.schema, method="json_schema", include_raw=True
            )
            failure: ExecutorError | None = None
            out: Any = None
            try:
                out = chain.invoke(
                    call.prompt, config={"run_id": call.run_id, "run_name": "fh.model_call"}
                )
            except Exception as exc:
                failure = _to_error(exc)
            if transport.unreadable_reply:
                failure = ExecutorError(ErrorKind.OTHER)  # not retried; the gateway charges it all
            if failure is not None:
                # Raised outside the except block, so nothing from the original error (its text,
                # its traceback) is chained to ours.
                raise failure
            raw = out["raw"]
            parsed = out["parsed"]
            return ExecutorResponse(
                stop_reason=raw.response_metadata.get("stop_reason"),
                usage=_usage_from(raw.response_metadata),
                parsed=_plain(parsed),
            )
        finally:
            http_client.close()


def _plain(parsed: object) -> object:
    """The answer as plain data. By alias, so the schema accepts it again; no warnings, which
    could print answer text."""
    if hasattr(parsed, "model_dump"):
        return parsed.model_dump(mode="json", by_alias=True, warnings=False)
    return parsed
