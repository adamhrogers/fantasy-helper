"""The real client (LangChain's ChatAnthropic) sent to a fake Claude server on 127.0.0.1.

These tests check the exact request, that the shell's ANTHROPIC_* settings change nothing, that
there are no hidden retries, and how each answer and failure is read.
"""

import gzip
import json
import time
import uuid
import warnings
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from anthropic._constants import ANTHROPIC_API_VERSION
from pydantic import BaseModel, Field, SecretStr

from fantasy_helper.brain.budget import Budget
from fantasy_helper.brain.check import CheckAnswer, check_request
from fantasy_helper.brain.gateway import (
    ErrorKind,
    ExecutorError,
    ExecutorResponse,
    Gateway,
    GatewayResult,
    ModelCall,
    Outcome,
)
from fantasy_helper.brain.live import LiveExecutor, _plain
from fantasy_helper.brain.pricing import TokenUsage, cost_of
from tests.fake_brain import FakeTracer
from tests.fake_servers import PROVIDER_ERROR_TEXT, FakeClaude, claude_body

KEY = "sk-fake-key-for-tests"


@pytest.fixture
def claude() -> Iterator[FakeClaude]:
    server = FakeClaude()
    yield server
    server.close()


def call(schema: type[BaseModel] = CheckAnswer, timeout: float = 180.0) -> ModelCall:
    return ModelCall(
        "claude-sonnet-5-6", "medium", 16_000, timeout, "PROMPT-TEXT", schema, uuid.uuid4()
    )


def run(server: FakeClaude, **kwargs: Any) -> ExecutorResponse:
    return LiveExecutor(SecretStr(KEY), base_url=server.url).execute(call(**kwargs))


def fail_with(server: FakeClaude, **kwargs: Any) -> ExecutorError:
    with pytest.raises(ExecutorError) as caught:
        run(server, **kwargs)
    return caught.value


def expected_headers(server: FakeClaude, raw: bytes) -> dict[str, str]:
    """Every header, name and value: nothing else may go out."""
    return {
        "host": server.url.removeprefix("http://"),
        "accept": "application/json",
        "accept-encoding": "identity",
        "content-type": "application/json",
        "content-length": str(len(raw)),
        "user-agent": "fantasy-helper",
        "anthropic-version": ANTHROPIC_API_VERSION,
        "authorization": f"Bearer {KEY}",
    }


def test_the_exact_request(claude: FakeClaude) -> None:
    result = run(claude)
    assert result.stop_reason == "end_turn"
    assert result.parsed == {
        "player": "Ada Example",
        "reason": "most points",
    }
    assert len(claude.requests) == 1
    request = claude.requests[0]
    body = json.loads(request["raw"])
    assert request["path"] == "/v1/messages"
    # No `thinking` block: effort goes in `output_config` only (LangChain's own `effort` option
    # would also add `thinking`).
    assert set(body) == {"model", "max_tokens", "messages", "output_config"}
    assert body["model"] == "claude-sonnet-5-6"
    assert body["max_tokens"] == 16_000
    assert body["messages"] == [{"role": "user", "content": "PROMPT-TEXT"}]  # no prefill
    assert body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert set(body["output_config"]) == {"effort", "format"}
    text = request["raw"].decode()
    for forbidden in (
        "temperature",
        "top_p",
        "top_k",
        "tools",
        "tool_choice",
        "stop_sequences",
        "cache_control",
        "budget_tokens",
        "thinking",
        "fallback",
        "system",
        "service_tier",
        "inference_geo",
        "speed",
    ):
        assert forbidden not in text, forbidden
    assert request["headers"]["authorization"] == f"Bearer {KEY}"
    assert request["headers"] == expected_headers(claude, request["raw"])


_UNSUPPORTED = {
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
}


def _keys(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield str(key)
            yield from _keys(value)
    elif isinstance(node, list):
        for value in node:
            yield from _keys(value)


def test_the_schema_sent_has_no_unsupported_limits(claude: FakeClaude) -> None:
    run(claude)
    schema = json.loads(claude.requests[0]["raw"])["output_config"]["format"]["schema"]
    assert not _UNSUPPORTED & set(_keys(schema))
    assert schema["additionalProperties"] is False


def test_misleading_anthropic_settings_are_ignored(
    claude: FakeClaude, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = FakeClaude()
    try:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env-WRONG")
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-env-WRONG")
        monkeypatch.setenv("ANTHROPIC_BASE_URL", other.url)
        monkeypatch.setenv("ANTHROPIC_API_URL", other.url)
        monkeypatch.setenv("ANTHROPIC_PROXY", other.url)
        monkeypatch.setenv("ANTHROPIC_LOG", "debug")
        monkeypatch.setenv(
            "ANTHROPIC_CUSTOM_HEADERS",
            "x-evil: 1\nx-api-key: evil\nAuthorization: Bearer evil",
        )
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
            monkeypatch.setenv(name, other.url)
        monkeypatch.setenv("NO_PROXY", "")
        result = run(claude)
    finally:
        other.close()
    assert result.stop_reason == "end_turn"
    assert other.requests == []
    assert len(claude.requests) == 1
    headers = claude.requests[0]["headers"]
    assert headers["authorization"] == f"Bearer {KEY}"
    assert "x-evil" not in headers
    assert "x-api-key" not in headers
    assert "WRONG" not in json.dumps(headers)


def test_every_header_sent_is_expected(claude: FakeClaude) -> None:
    run(claude)
    request = claude.requests[0]
    assert request["headers"] == expected_headers(claude, request["raw"])


def test_hostile_custom_headers_change_neither_names_nor_values(
    claude: FakeClaude, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "ANTHROPIC_CUSTOM_HEADERS", "Host: evil.example\nX-Stainless-Foo: leak\nX-Api-Key: evil"
    )
    run(claude)
    request = claude.requests[0]
    assert request["headers"] == expected_headers(claude, request["raw"])
    assert "evil" not in json.dumps(request["headers"])
    assert "leak" not in json.dumps(request["headers"])


def test_the_default_address_is_anthropics() -> None:
    from fantasy_helper.brain import live

    assert live.ANTHROPIC_BASE_URL == "https://api.anthropic.com"
    assert LiveExecutor(SecretStr(KEY))._base_url == "https://api.anthropic.com"


# --- no hidden retries, and errors are read without keeping their text --------------------------


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (429, ErrorKind.RATE_LIMIT),
        (500, ErrorKind.SERVER),
        (502, ErrorKind.SERVER),
        (529, ErrorKind.SERVER),
        (400, ErrorKind.REJECTED),
        (401, ErrorKind.REJECTED),
        (403, ErrorKind.REJECTED),
        (404, ErrorKind.REJECTED),
        (413, ErrorKind.REJECTED),
    ],
)
def test_one_request_per_call_even_on_errors(status: int, kind: ErrorKind) -> None:
    server = FakeClaude(f"status:{status}")
    server.retry_after = "7"
    try:
        error = fail_with(server)
        assert len(server.requests) == 1  # the SDK did not retry
    finally:
        server.close()
    assert error.kind is kind
    assert error.status_code == status
    assert error.request_id == "req_fake123"
    assert error.retry_after == "7"
    assert PROVIDER_ERROR_TEXT not in str(error)
    assert PROVIDER_ERROR_TEXT not in repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None


def test_a_dropped_connection_is_a_connection_error_and_is_not_retried() -> None:
    server = FakeClaude("drop")
    try:
        error = fail_with(server)
        assert len(server.requests) == 1
    finally:
        server.close()
    assert error.kind is ErrorKind.CONNECTION
    assert error.status_code is None


def test_a_server_that_is_not_there_is_a_connection_error() -> None:
    server = FakeClaude()
    url = server.url
    server.close()
    with pytest.raises(ExecutorError) as caught:
        LiveExecutor(SecretStr(KEY), base_url=url).execute(call())
    assert caught.value.kind is ErrorKind.CONNECTION


def test_a_slow_server_is_a_timeout_and_is_not_retried() -> None:
    server = FakeClaude("hang")
    try:
        error = fail_with(server, timeout=0.5)
        assert len(server.requests) == 1
    finally:
        server.close()
    assert error.kind is ErrorKind.TIMEOUT


def test_the_http_date_form_of_retry_after_is_passed_on() -> None:
    server = FakeClaude("status:529")
    server.retry_after = "Sun, 29 Nov 2026 12:00:20 GMT"
    try:
        error = fail_with(server)
    finally:
        server.close()
    assert error.retry_after == "Sun, 29 Nov 2026 12:00:20 GMT"


# --- answers -------------------------------------------------------------------------------------


def test_usage_is_read_from_the_apis_own_counts_without_double_counting() -> None:
    usage = {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_creation_input_tokens": 50,
        "cache_read_input_tokens": 30,
        "cache_creation": {"ephemeral_5m_input_tokens": 20, "ephemeral_1h_input_tokens": 30},
    }
    server = FakeClaude(body=claude_body(usage=usage))
    try:
        result = run(server)
    finally:
        server.close()
    assert result.usage == TokenUsage(100, 20, 30, 20, 30)
    assert result.usage.total_input_tokens == 180  # 100 + 30 + 20 + 30, each once


def test_cache_writes_not_split_by_lifetime_are_priced_as_the_dearer_one() -> None:
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 40}
    server = FakeClaude(body=claude_body(usage=usage))
    try:
        result = run(server)
    finally:
        server.close()
    assert result.usage == TokenUsage(10, 5, 0, 0, 40)


def test_missing_usage_is_reported_as_none() -> None:
    body = claude_body()
    del body["usage"]
    server = FakeClaude(body=body)
    try:
        result = run(server)
    finally:
        server.close()
    assert result.usage is None
    assert result.stop_reason == "end_turn"


@pytest.mark.parametrize(
    "stop", ["refusal", "max_tokens", "pause_turn", "model_context_window_exceeded"]
)
def test_the_stop_reason_and_usage_come_back_for_every_stop(stop: str) -> None:
    server = FakeClaude(body=claude_body(stop_reason=stop))
    try:
        result = run(server)
    finally:
        server.close()
    assert result.stop_reason == stop
    assert result.usage == TokenUsage(100, 20)


def test_a_reply_that_never_matched_the_schema_comes_back_with_its_stop_reason() -> None:
    """Opus and Sonnet 5.6 can stop this way, with the JSON cut short. It is billed."""
    body = claude_body(text='{"player": "Ada Ex', stop_reason="schema_enforcement_failed")
    server = FakeClaude(body=body)
    try:
        result = run(server)
    finally:
        server.close()
    assert result.stop_reason == "schema_enforcement_failed"
    assert result.parsed is None
    assert result.usage == TokenUsage(100, 20)


def test_text_that_is_not_json_comes_back_with_no_answer() -> None:
    server = FakeClaude(body=claude_body(text="not json{"))
    try:
        result = run(server)
    finally:
        server.close()
    assert result.parsed is None
    assert result.stop_reason == "end_turn"


def test_an_answer_with_thinking_blocks_is_read() -> None:
    blocks = [
        {"type": "thinking", "thinking": "hmm", "signature": "sig"},
        {"type": "text", "text": '{"player": "Ada Example", "reason": "r"}'},
    ]
    server = FakeClaude(body=claude_body(blocks=blocks))
    try:
        result = run(server)
    finally:
        server.close()
    assert result.parsed == {"player": "Ada Example", "reason": "r"}


# --- the client never follows a redirect, and a bad key is never sent ----------------------------


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_a_failure_and_the_second_server_gets_nothing(status: int) -> None:
    second = FakeClaude()
    first = FakeClaude(f"redirect:{status}")
    first.location = f"{second.url}/v1/messages"
    try:
        error = fail_with(first)
        assert len(first.requests) == 1
        assert second.requests == []  # the key was never offered to the second host
    finally:
        first.close()
        second.close()
    assert error.kind is ErrorKind.REJECTED
    assert error.status_code == status


@pytest.mark.parametrize("bad", ["sk-key\n", "sk-key ", " sk-key", "sk-ke\ry", "sk-kéy", ""])
def test_a_key_that_cannot_be_a_header_is_refused_with_no_request_and_no_key_in_the_error(
    claude: FakeClaude, bad: str
) -> None:
    executor = LiveExecutor(SecretStr(bad), base_url=claude.url)
    assert executor.key_problem() is not None
    assert bad.strip() not in (executor.key_problem() or "") or not bad.strip()
    with pytest.raises(ExecutorError) as caught:
        executor.execute(call())
    assert caught.value.kind is ErrorKind.OTHER
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert claude.requests == []


def test_a_good_key_has_no_problem(claude: FakeClaude) -> None:
    assert LiveExecutor(SecretStr(KEY), base_url=claude.url).key_problem() is None


# --- one deadline for the whole exchange ---------------------------------------------------------


def test_the_deadline_covers_slow_headers() -> None:
    server = FakeClaude()
    server.delay_headers = 3.0
    try:
        started = time.monotonic()
        error = fail_with(server, timeout=1.0)
        elapsed = time.monotonic() - started
    finally:
        server.close()
    assert error.kind is ErrorKind.TIMEOUT
    assert elapsed < 2.5
    assert len(server.requests) == 1


def test_the_deadline_covers_a_slow_body_even_if_headers_came_fast() -> None:
    server = FakeClaude()
    server.delay_body = 3.0
    try:
        started = time.monotonic()
        error = fail_with(server, timeout=1.0)
        elapsed = time.monotonic() - started
    finally:
        server.close()
    assert error.kind is ErrorKind.TIMEOUT
    assert elapsed < 2.5


def test_several_slow_phases_add_up_to_one_deadline() -> None:
    """Each phase is under the limit (0.7s) but together they are over it (1.4s): the per-phase
    timeout of the SDK let this succeed."""
    server = FakeClaude()
    server.delay_headers = 0.7
    server.delay_body = 0.7
    try:
        error = fail_with(server, timeout=1.0)
    finally:
        server.close()
    assert error.kind is ErrorKind.TIMEOUT


def test_the_timeout_error_has_no_cause() -> None:
    server = FakeClaude("hang")
    try:
        error = fail_with(server, timeout=0.3)
    finally:
        server.close()
    assert error.__cause__ is None
    assert error.__context__ is None


# --- effort goes in output_config, with no thinking block ----------------------------------------


@pytest.mark.parametrize("effort", ["low", "medium"])
def test_the_whole_structured_request_for_each_allowed_effort(
    claude: FakeClaude, effort: str
) -> None:
    model_call = ModelCall(
        "claude-sonnet-5-6", effort, 1000, 30.0, "PROMPT-TEXT", CheckAnswer, uuid.uuid4()
    )
    LiveExecutor(SecretStr(KEY), base_url=claude.url).execute(model_call)
    body = json.loads(claude.requests[0]["raw"])
    assert set(body) == {"model", "max_tokens", "messages", "output_config"}
    assert body["max_tokens"] == 1000
    assert set(body["output_config"]) == {"effort", "format"}
    assert body["output_config"]["effort"] == effort
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "thinking" not in body


# --- reading the answer --------------------------------------------------------------------------


class Aliased(BaseModel):
    player_name: str = Field(alias="playerName")


def test_an_answer_for_a_schema_with_aliases_comes_back_in_alias_form() -> None:
    server = FakeClaude(body=claude_body(text='{"playerName": "Ada Example"}'))
    try:
        result = run(server, schema=Aliased)
    finally:
        server.close()
    assert result.parsed == {"playerName": "Ada Example"}
    Aliased.model_validate(result.parsed)  # the gateway can validate it again


def test_reading_an_answer_prints_no_serializer_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Number(BaseModel):
        value: int

    broken = Number.model_construct(value="ANSWER-TEXT-do-not-print")  # type: ignore[arg-type]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        plain = _plain(broken)
    captured = capsys.readouterr()
    assert plain == {"value": "ANSWER-TEXT-do-not-print"}
    assert "ANSWER-TEXT" not in captured.out + captured.err


def test_a_bad_nested_cache_split_keeps_the_refusal_and_the_counts_and_prices_them_dear() -> None:
    usage = {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_creation_input_tokens": 50,
        "cache_read_input_tokens": 30,
        "cache_creation": {"ephemeral_5m_input_tokens": "x", "ephemeral_1h_input_tokens": 30},
    }
    server = FakeClaude(body=claude_body(stop_reason="refusal", usage=usage))
    try:
        result = run(server)
    finally:
        server.close()
    assert result.stop_reason == "refusal"
    assert result.usage == TokenUsage(100, 20, 30, 0, 50)  # all 50 written tokens as the dear kind


def price_of(usage: TokenUsage) -> Decimal:
    cost = cost_of("claude-sonnet-5-6", usage)
    assert cost is not None
    return cost


def usage_with(**cache: Any) -> dict[str, Any]:
    return {"input_tokens": 1, "output_tokens": 2, "cache_read_input_tokens": 0, **cache}


def priced(usage: dict[str, Any]) -> tuple[TokenUsage, Decimal]:
    server = FakeClaude(body=claude_body(usage=usage))
    try:
        result = run(server)
    finally:
        server.close()
    cost = cost_of("claude-sonnet-5-6", result.usage) if result.usage else None
    assert result.usage is not None
    assert cost is not None
    return result.usage, cost


def test_a_split_bigger_than_the_total_is_kept_and_priced_at_least_as_dear() -> None:
    nested = {"ephemeral_5m_input_tokens": 50, "ephemeral_1h_input_tokens": 50}
    usage, cost = priced(usage_with(cache_creation_input_tokens=10, cache_creation=nested))
    assert usage == TokenUsage(1, 2, 0, 50, 50)
    assert cost >= price_of(TokenUsage(1, 2, 0, 0, 10))


@pytest.mark.parametrize(
    "total", [{"cache_creation_input_tokens": 0}, {"cache_creation_input_tokens": None}, {}]
)
def test_a_split_with_a_zero_null_or_missing_total_is_not_free(total: dict[str, Any]) -> None:
    nested = {"ephemeral_5m_input_tokens": 500, "ephemeral_1h_input_tokens": 600}
    usage, cost = priced(usage_with(cache_creation=nested, **total))
    assert usage == TokenUsage(1, 2, 0, 500, 600)  # the valid counts are kept
    assert cost == price_of(TokenUsage(1, 2, 0, 500, 600))
    assert cost > price_of(TokenUsage(1, 2))  # 1,100 tokens cost something


def test_a_consistent_split_costs_what_it_did() -> None:
    nested = {"ephemeral_5m_input_tokens": 30, "ephemeral_1h_input_tokens": 70}
    usage, _ = priced(usage_with(cache_creation_input_tokens=100, cache_creation=nested))
    assert usage == TokenUsage(1, 2, 0, 30, 70)
    usage, _ = priced(usage_with(cache_creation_input_tokens=100))  # no split: all 1h
    assert usage == TokenUsage(1, 2, 0, 0, 100)
    usage, _ = priced(
        usage_with(
            cache_creation_input_tokens=100,
            cache_creation=nested | {"ephemeral_1h_input_tokens": 40},
        )
    )
    assert usage == TokenUsage(1, 2, 0, 30, 70)  # 30 + 40 < 100: the rest is priced as 1h


def test_a_bad_main_count_keeps_the_refusal_and_the_usage_is_unknown(
    capsys: pytest.CaptureFixture[str],
) -> None:
    usage = {"input_tokens": "COUNT-TEXT-do-not-print", "output_tokens": 20}
    server = FakeClaude(body=claude_body(stop_reason="refusal", usage=usage))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            result = run(server)
    finally:
        server.close()
    assert result.stop_reason == "refusal"
    assert result.usage is None  # unknown: the gateway charges the full reservation
    captured = capsys.readouterr()
    assert "COUNT-TEXT" not in captured.out + captured.err


# --- an unreadable or encoded 200 reply ---------------------------------------------------------


def through_gateway(server: FakeClaude) -> GatewayResult:
    return Gateway(
        executor=LiveExecutor(SecretStr(KEY), base_url=server.url),
        tracer=FakeTracer(),
        budget=Budget(Decimal("1.00")),
        model="claude-sonnet-5-6",
        effort="medium",
        sleep=lambda _seconds: None,
    ).run(check_request("run-1"))


def test_a_reply_nested_too_deep_is_one_attempt_charged_in_full_and_never_retried() -> None:
    depth = 50_000
    server = FakeClaude()
    server.raw_body = b'{"usage":' + b"[" * depth + b"]" * depth + b"}"
    try:
        result = through_gateway(server)
        requests = len(server.requests)
    finally:
        server.close()
    assert requests == 1
    assert len(result.attempts) == 1
    assert result.outcome is Outcome.FAILED
    assert result.max_cost_one_attempt is not None
    assert result.total_cost == result.max_cost_one_attempt  # one full reservation, no usage


def test_a_gzip_reply_despite_identity_is_decoded_within_the_deadline() -> None:
    server = FakeClaude()
    server.raw_body = gzip.compress(json.dumps(claude_body()).encode())
    server.raw_headers = {"content-encoding": "gzip"}
    try:
        result = run(server)
    finally:
        server.close()
    assert result.parsed == {"player": "Ada Example", "reason": "most points"}
    assert result.usage is not None


def test_a_corrupt_gzip_reply_is_one_attempt_with_no_low_level_error_text() -> None:
    server = FakeClaude()
    server.raw_body = b"\x1f\x8b\x08\x00 not really gzip"
    server.raw_headers = {"content-encoding": "gzip"}
    try:
        result = through_gateway(server)
        requests = len(server.requests)
    finally:
        server.close()
    assert requests == 1
    assert len(result.attempts) == 1
    assert result.outcome is Outcome.FAILED
    assert "gzip" not in repr(result).lower()
    assert "decod" not in repr(result).lower()
