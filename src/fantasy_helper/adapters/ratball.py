"""RatBall's MCP server: signing in to it, and asking for a team's projections (ADR 0060).

RatBall signs in a person, not a program: OAuth with PKCE, where the app names itself with a public
document instead of a registered ID (`oauth/ratball-client.json`, in this public repository). It
holds no secret. The addresses below are fixed, so nothing RatBall answers can send a login
elsewhere, and requests that carry one never follow a redirect.
"""

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

import httpx
from pydantic import SecretStr

from fantasy_helper.domain.ports import Clock, SystemClock

ISSUER = "https://ratball.ca"
MCP_URL = f"{ISSUER}/mcp"
AUTHORIZE_URL = f"{ISSUER}/oauth/authorize"
TOKEN_URL = f"{ISSUER}/oauth/token"
SCOPE = "leagues"
CLIENT_ID = (
    "https://raw.githubusercontent.com/adamhrogers/fantasy-helper/main/oauth/ratball-client.json"
)
CALLBACK_PORT = 8765
REDIRECT_URI = f"http://127.0.0.1:{CALLBACK_PORT}/callback"
PROTOCOL_VERSION = "2025-06-18"
TIMEOUT_SECONDS = 20.0
MAX_ANSWER_BYTES = 5_000_000  # a team is about 10 KB


class RatballError(Exception):
    """RatBall refused or failed a request. Never holds a token or anything RatBall wrote."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class RatballToolError(Exception):
    """RatBall answered, but its tool couldn't do it: a league it can't open, or a passing fault.
    Never holds what RatBall wrote."""


class RatballFormatError(Exception):
    """An answer in a shape we don't know."""


@dataclass(frozen=True)
class SignIn:
    """One attempt to sign in: where to send the person, and what proves the answer is for it."""

    url: str
    state: str
    verifier: SecretStr


@dataclass(frozen=True)
class Tokens:
    access: SecretStr
    refresh: SecretStr | None  # None: RatBall kept the one it was asked with


@dataclass(frozen=True)
class ToolAnswer:
    message: bytes  # the JSON-RPC message, exactly as RatBall wrote it
    fetched_at: datetime


def start_sign_in() -> SignIn:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    state = secrets.token_urlsafe(32)
    query = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPE,
        "state": state,
        "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
        "resource": MCP_URL,
    }
    return SignIn(f"{AUTHORIZE_URL}?{urlencode(query)}", state, SecretStr(verifier))


def finish_sign_in(client: httpx.Client, code: str, sign_in: SignIn) -> tuple[SecretStr, SecretStr]:
    """(access token, refresh token)."""
    tokens = _tokens(
        client,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": sign_in.verifier.get_secret_value(),
        },
    )
    if tokens.refresh is None:  # the morning run could never sign in again
        raise RatballFormatError("a sign-in with no refresh token")
    return tokens.access, tokens.refresh


def refresh(client: httpx.Client, refresh_token: SecretStr) -> Tokens:
    """A new access token. RatBall may replace the refresh token too, which ends the old one, so
    the caller saves the new one before anything else. Asked once: a repeat could be refused."""
    return _tokens(
        client,
        {"grant_type": "refresh_token", "refresh_token": refresh_token.get_secret_value()},
    )


def _tokens(client: httpx.Client, form: dict[str, str]) -> Tokens:
    response = client.post(
        TOKEN_URL,
        data=form | {"client_id": CLIENT_ID, "resource": MCP_URL},
        follow_redirects=False,
        timeout=TIMEOUT_SECONDS,
    )
    if response.status_code != 200:
        # OAuth answers 400 for a refresh token that ran out or was cancelled: sign in again.
        refused = response.status_code == 400 and _error_code(response) == "invalid_grant"
        raise RatballError("RatBall refused the sign-in", 401 if refused else response.status_code)
    data = json.loads(response.content)
    access = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(access, str) or not access:
        raise RatballFormatError("a sign-in with no access token")
    renewed = data.get("refresh_token")
    return Tokens(SecretStr(access), SecretStr(renewed) if renewed else None)


def _error_code(response: httpx.Response) -> object:
    try:
        data = json.loads(response.content)
    except ValueError:
        return None
    return data.get("error") if isinstance(data, dict) else None


class RatballMcp:
    """The few parts of MCP this needs: say hello, then call a tool."""

    def __init__(
        self,
        client: httpx.Client,
        access: SecretStr,
        *,
        clock: Clock | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._monotonic = monotonic
        self._client = client
        self._access = access
        self._clock = clock or SystemClock()
        self._session: str | None = None
        self._version: str | None = None
        self._last_id = 0

    def connect(self) -> None:
        headers, message = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "fantasy-helper", "version": "0.1"},
            },
        )
        result = json.loads(message).get("result")
        if not isinstance(result, dict):
            raise RatballFormatError("no answer to the greeting")
        self._session = headers.get("mcp-session-id")
        self._version = str(result.get("protocolVersion") or PROTOCOL_VERSION)
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, tool: str, arguments: dict[str, Any], *, timeout: float) -> ToolAnswer:
        _, message = self._request(
            "tools/call", {"name": tool, "arguments": arguments}, timeout=timeout
        )
        return ToolAnswer(message, self._clock.now())

    def _request(
        self, method: str, params: dict[str, Any], *, timeout: float = TIMEOUT_SECONDS
    ) -> tuple[httpx.Headers, bytes]:
        self._last_id += 1
        headers, message = self._post(
            {"jsonrpc": "2.0", "id": self._last_id, "method": method, "params": params},
            request_id=self._last_id,
            timeout=timeout,
        )
        if message is None:
            raise RatballFormatError("no answer to the request")
        return headers, message

    def _post(
        self,
        body: dict[str, Any],
        *,
        request_id: int | None = None,
        timeout: float = TIMEOUT_SECONDS,
    ) -> tuple[httpx.Headers, bytes | None]:
        """Send one message, and read until its answer has come. A server may keep an event stream
        open after that, or keep it alive without ever answering, and httpx's timeout only limits
        each read. So the whole answer gets `timeout` seconds."""
        headers = {
            "Authorization": f"Bearer {self._access.get_secret_value()}",
            "Accept": "application/json, text/event-stream",
        }
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        if self._version:
            headers["MCP-Protocol-Version"] = self._version
        deadline = self._monotonic() + timeout
        with self._client.stream(
            "POST", MCP_URL, json=body, headers=headers, follow_redirects=False, timeout=timeout
        ) as response:
            if response.status_code not in (200, 202):
                raise RatballError("RatBall refused a request", response.status_code)
            if request_id is None:
                return response.headers, None
            stream = response.headers.get("content-type", "").startswith("text/event-stream")
            received = b""
            for chunk in response.iter_bytes():
                received += chunk
                if stream and (found := _in_stream(received, request_id)) is not None:
                    return response.headers, found
                if len(received) > MAX_ANSWER_BYTES:
                    raise RatballFormatError("an answer far too long")
                if self._monotonic() > deadline:
                    raise httpx.ReadTimeout("the answer took too long")
            if not stream and _answers(received, request_id):
                return response.headers, received
            return response.headers, None


def _in_stream(received: bytes, request_id: int) -> bytes | None:
    """The answer among the events that have fully arrived. An event ends at a blank line, and may
    spread its data over several lines."""
    *events, _unfinished = received.replace(b"\r\n", b"\n").split(b"\n\n")
    for event in events:
        data = b"\n".join(
            line[5:].removeprefix(b" ") for line in event.split(b"\n") if line.startswith(b"data:")
        )
        if data.strip() and _answers(data, request_id):
            return data
    return None


def _answers(message: bytes, request_id: int) -> bool:
    data = json.loads(message)
    return isinstance(data, dict) and data.get("id") == request_id


def read_tool(message: bytes) -> dict[str, Any]:
    """What a tool returned. A tool that failed says so inside a normal answer."""
    data = json.loads(message)
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, dict):
        raise RatballToolError("an error instead of a result")
    if result.get("isError"):
        raise RatballToolError("a tool that failed")
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and "roster" in structured:
        return structured
    for part in result.get("content") or []:
        if isinstance(part, dict) and part.get("type") == "text":
            try:
                payload = json.loads(part["text"])
            except ValueError as exc:
                raise RatballFormatError("a tool answer that isn't data") from exc
            if isinstance(payload, dict):
                return payload
    raise RatballFormatError("a tool answer with nothing in it")
