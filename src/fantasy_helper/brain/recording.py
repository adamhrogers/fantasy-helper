"""Redacting a recorded Claude reply before it is saved as a test fixture (M4 A2, ADR 0012).

Only the reply body is ever recorded: never headers, never the request. `redact_reply` keeps an
allowlist (the text blocks, the stop reason, the model name and the token counts) and drops
everything else: the message id, thinking blocks and their signatures, tool and server blocks,
containers and any field the API adds later. `verify_clean` then checks the result on its own
terms, so a slip in the redactor stops the write instead of reaching git.
"""

import json
import re
from typing import Any

_TOP_KEYS = ("type", "role", "model", "content", "stop_reason", "stop_sequence", "usage")
_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)
_BANNED_KEYS = frozenset({"id", "request_id", "signature", "container", "thinking", "data"})
_ID_TEXT = re.compile(r"\b(msg|req|toolu|srvtoolu)_[A-Za-z0-9]{6,}")


class UnsafeRecordingError(ValueError):
    """The reply still holds something that must not be saved."""


def redact_reply(raw: bytes) -> dict[str, Any]:
    """The reply with only allowlisted fields. Raises `UnsafeRecordingError` if it isn't a JSON
    object."""
    try:
        body = json.loads(raw)
    except ValueError:
        raise UnsafeRecordingError("the reply is not JSON") from None
    if not isinstance(body, dict):
        raise UnsafeRecordingError("the reply is not a JSON object")
    out: dict[str, Any] = {k: body[k] for k in _TOP_KEYS if k in body and k != "content"}
    out["content"] = [
        {"type": "text", "text": block["text"]}
        for block in body.get("content") or []
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    usage = body.get("usage")
    if isinstance(usage, dict):
        out["usage"] = {
            k: usage[k]
            for k in _USAGE_KEYS
            if isinstance(usage.get(k), int) and not isinstance(usage.get(k), bool)
        }
    else:
        out.pop("usage", None)
    for key in ("type", "role", "model", "stop_reason", "stop_sequence"):
        if key in out and out[key] is not None and not isinstance(out[key], str):
            del out[key]
    return out


def _walk(value: Any, path: str, problems: list[str]) -> None:
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in _BANNED_KEYS:
                problems.append(f"{path}.{key} is a field that must not be saved")
            _walk(inner, f"{path}.{key}", problems)
        kind = value.get("type")
        if isinstance(kind, str) and ("thinking" in kind or kind.startswith(("tool", "server"))):
            problems.append(f"{path} is a {kind} block")
    elif isinstance(value, list):
        for n, inner in enumerate(value):
            _walk(inner, f"{path}[{n}]", problems)
    elif isinstance(value, str) and _ID_TEXT.search(value):
        problems.append(f"{path} holds text shaped like an API id")


def verify_clean(body: dict[str, Any]) -> None:
    """Raises `UnsafeRecordingError` naming every problem: a field outside the allowlist, an id, a
    thinking or tool block, or text shaped like an API id. Never prints the values."""
    problems = [f"top-level field {k!r} is not allowed" for k in body if k not in _TOP_KEYS]
    _walk(body, "$", problems)
    if problems:
        raise UnsafeRecordingError("; ".join(problems))
