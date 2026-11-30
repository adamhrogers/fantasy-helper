"""Fake Claude and LangSmith servers on 127.0.0.1, for tests that send the real clients somewhere.

Both listen on an OS-chosen port and record every request. `mode` decides what they do:
"ok", "status:NNN" (an error with a made-up provider message), "hang" (never answers) or "drop"
(closes the connection) or "redirect:NNN" (answers with that status and a `location`). Also:
`delay_headers` and `delay_body` (seconds a normal answer is held back before its headers and
before the last half of its body) and, on the LangSmith fake, `path_status` (a status for a path).
"""

import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PROVIDER_ERROR_TEXT = "PROVIDER-ERROR-TEXT-do-not-show"
LANGSMITH_ERROR_TEXT = "LANGSMITH-ERROR-TEXT-do-not-show"
HANG_SECONDS = 20.0


def claude_body(
    text: str = '{"player": "Ada Example", "reason": "most points"}',
    stop_reason: str = "end_turn",
    usage: dict[str, Any] | None = None,
    blocks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": blocks if blocks is not None else [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage
        or {
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    }


class _Server:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.requests: list[dict[str, Any]] = []
        self.retry_after: str | None = None
        self.body: dict[str, Any] = {}
        self.location: str | None = None
        self.delay_headers = 0.0
        self.delay_body = 0.0
        self.raw_body: bytes | None = None  # sent as the 200 reply as it is, instead of JSON
        self.raw_headers: dict[str, str] = {}  # extra headers for that reply
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _handle(self) -> None:
                length = int(self.headers.get("content-length", 0))
                raw = self.rfile.read(length) if length else b""
                outer.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "raw": raw,
                    }
                )
                status, payload, extra = outer.respond(self.path)
                if status == 0:  # hang
                    time.sleep(HANG_SECONDS)
                    return
                if status < 0:  # drop
                    self.connection.shutdown(socket.SHUT_RDWR)  # really close it, not just ours
                    self.close_connection = True
                    return
                data = json.dumps(payload).encode()
                if status == 200 and outer.raw_body is not None:
                    data = outer.raw_body
                    extra = {**extra, **outer.raw_headers}
                if status == 200 and outer.delay_headers:
                    time.sleep(outer.delay_headers)
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                for key, value in extra.items():
                    self.send_header(key, value)
                self.end_headers()
                if status == 200 and outer.delay_body:
                    half = len(data) // 2
                    self.wfile.write(data[:half])
                    self.wfile.flush()
                    time.sleep(outer.delay_body)
                    self.wfile.write(data[half:])
                else:
                    self.wfile.write(data)

            do_GET = do_POST = do_PATCH = _handle  # noqa: N815

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def respond(self, path: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        raise NotImplementedError

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def json_bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r["raw"]) for r in self.requests if r["raw"]]


class FakeClaude(_Server):
    def __init__(self, mode: str = "ok", body: dict[str, Any] | None = None) -> None:
        super().__init__(mode)
        self.body = body if body is not None else claude_body()

    def respond(self, path: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        if self.mode == "hang":
            return 0, {}, {}
        if self.mode == "drop":
            return -1, {}, {}
        if self.mode.startswith("redirect:"):
            return int(self.mode.split(":")[1]), {}, {"location": self.location or ""}
        if self.mode.startswith("status:"):
            extra = {"request-id": "req_fake123"}
            if self.retry_after is not None:
                extra["retry-after"] = self.retry_after
            error = {
                "type": "error",
                "error": {"type": "api_error", "message": PROVIDER_ERROR_TEXT},
            }
            return int(self.mode.split(":")[1]), error, extra
        return 200, self.body, {}


class FakeLangSmith(_Server):
    def __init__(self, mode: str = "ok") -> None:
        super().__init__(mode)
        self.path_status: dict[str, int] = {}

    def respond(self, path: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        if path.startswith("/info"):
            return 200, {"version": "test"}, {}
        if path.split("?")[0] in self.path_status:
            return self.path_status[path.split("?")[0]], {"error": LANGSMITH_ERROR_TEXT}, {}
        if self.mode.startswith("redirect:"):
            return int(self.mode.split(":")[1]), {}, {"location": self.location or ""}
        if self.mode == "hang":
            return 0, {}, {}
        if self.mode == "drop":
            return -1, {}, {}
        if self.mode.startswith("status:"):
            return int(self.mode.split(":")[1]), {"error": LANGSMITH_ERROR_TEXT}, {}
        return 200, {}, {}

    def run_posts(self) -> list[dict[str, Any]]:
        return [
            r
            for r in self.requests
            if r["path"].split("?")[0] in ("/runs/multipart", "/runs/batch", "/runs")
        ]


@contextmanager
def serving(server: _Server) -> Iterator[Any]:
    try:
        yield server
    finally:
        server.close()
