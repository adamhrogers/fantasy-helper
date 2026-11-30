"""Recording a Claude reply as a fixture: only the body's allowlisted fields survive, and a slip in
the redactor is caught by `verify_clean` before anything is written."""

import json
import uuid
from typing import Any

import pytest
from pydantic import SecretStr

from fantasy_helper.brain.check import CheckAnswer
from fantasy_helper.brain.gateway import ExecutorError, ModelCall
from fantasy_helper.brain.live import LiveExecutor
from fantasy_helper.brain.recording import UnsafeRecordingError, redact_reply, verify_clean
from tests.fake_servers import FakeClaude, claude_body, serving

ANSWER = '{"player": "Ada Example", "reason": "most points"}'


def hostile_reply() -> dict[str, Any]:
    """Everything that must not reach git, in one reply."""
    body = claude_body(
        blocks=[
            {"type": "thinking", "thinking": "SECRET-THOUGHT", "signature": "SIG-abc"},
            {"type": "redacted_thinking", "data": "ENCRYPTED-BLOB"},
            {
                "type": "server_tool_use",
                "id": "srvtoolu_0123456789",
                "name": "web_search",
                "input": {},
            },
            {"type": "text", "text": ANSWER, "citations": None},
        ]
    )
    body["id"] = "msg_01ABCDEFGHIJKLMN"
    body["container"] = {"id": "container_1"}
    body["request_id"] = "req_01ABCDEFGHIJ"
    body["usage"] |= {"service_tier": "standard", "server_tool_use": {"web_search_requests": 0}}
    body["new_field_from_the_future"] = "?"
    return body


def test_only_the_allowlisted_body_survives() -> None:
    out = redact_reply(json.dumps(hostile_reply()).encode())
    verify_clean(out)
    assert out == {
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": [{"type": "text", "text": ANSWER}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    }
    text = json.dumps(out)
    for leaked in (
        "msg_01",
        "SECRET-THOUGHT",
        "SIG-abc",
        "ENCRYPTED",
        "srvtoolu",
        "container",
        "req_01",
        "service_tier",
        "future",
    ):
        assert leaked not in text


@pytest.mark.parametrize(
    "body",
    [
        {"id": "msg_x", "content": []},
        {"content": [{"type": "text", "text": "t", "id": "x"}]},
        {"content": [{"type": "thinking", "thinking": "t"}]},
        {"content": [{"type": "redacted_thinking"}]},
        {"content": [{"type": "tool_use", "name": "n"}]},
        {"content": [{"type": "server_tool_use"}]},
        {"content": [{"type": "text", "text": "t", "signature": "s"}]},
        {"content": [{"type": "text", "text": "see msg_01ABCDEFG for details"}]},
        {"content": [], "headers": {"request-id": "r"}},
    ],
)
def test_verify_clean_refuses_anything_outside_the_allowlist(body: dict[str, Any]) -> None:
    with pytest.raises(UnsafeRecordingError):
        verify_clean(body)


def test_its_errors_never_quote_the_values() -> None:
    with pytest.raises(UnsafeRecordingError) as caught:
        verify_clean({"id": "msg_SECRETVALUE1", "content": []})
    assert "SECRETVALUE" not in str(caught.value)


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]"])
def test_a_reply_that_is_not_an_object_is_refused(raw: bytes) -> None:
    with pytest.raises(UnsafeRecordingError):
        redact_reply(raw)


def test_the_live_executor_hands_each_successful_reply_body_to_on_reply() -> None:
    seen: list[bytes] = []
    with serving(FakeClaude(body=hostile_reply())) as claude:
        executor = LiveExecutor(SecretStr("sk-fake"), base_url=claude.url, on_reply=seen.append)
        result = executor.execute(
            ModelCall("claude-sonnet-5-5", "medium", 16_000, 60.0, "P", CheckAnswer, uuid.uuid4())
        )
    assert result.parsed == {"player": "Ada Example", "reason": "most points"}
    assert len(seen) == 1
    assert json.loads(seen[0]) == hostile_reply()  # the raw body; redaction is the caller's job


def test_on_reply_is_not_called_for_an_error() -> None:
    seen: list[bytes] = []
    with serving(FakeClaude("status:400")) as claude:
        executor = LiveExecutor(SecretStr("sk-fake"), base_url=claude.url, on_reply=seen.append)
        with pytest.raises(ExecutorError):
            executor.execute(
                ModelCall(
                    "claude-sonnet-5-5", "medium", 16_000, 60.0, "P", CheckAnswer, uuid.uuid4()
                )
            )
    assert seen == []
