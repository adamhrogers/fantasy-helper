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


class RatballError(Exception):
    """RatBall refused or failed a request. Never holds a token or anything RatBall wrote."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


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
        self, client: httpx.Client, access: SecretStr, *, clock: Clock | None = None
    ) -> None:
        self._client = client
        self._access = access
        self._clock = clock or SystemClock()
        self._session: str | None = None
        self._version: str | None = None
        self._last_id = 0

    def connect(self) -> None:
        response, message = self._request(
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
        self._session = response.headers.get("mcp-session-id")
        self._version = str(result.get("protocolVersion") or PROTOCOL_VERSION)
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, tool: str, arguments: dict[str, Any], *, timeout: float) -> ToolAnswer:
        _, message = self._request(
            "tools/call", {"name": tool, "arguments": arguments}, timeout=timeout
        )
        return ToolAnswer(message, self._clock.now())

    def _request(
        self, method: str, params: dict[str, Any], *, timeout: float = TIMEOUT_SECONDS
    ) -> tuple[httpx.Response, bytes]:
        self._last_id += 1
        request_id = self._last_id
        response = self._post(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
            timeout=timeout,
        )
        return response, _message(response, request_id)

    def _post(self, body: dict[str, Any], *, timeout: float = TIMEOUT_SECONDS) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self._access.get_secret_value()}",
            "Accept": "application/json, text/event-stream",
        }
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        if self._version:
            headers["MCP-Protocol-Version"] = self._version
        response = self._client.post(
            MCP_URL, json=body, headers=headers, follow_redirects=False, timeout=timeout
        )
        if response.status_code not in (200, 202):
            raise RatballError("RatBall refused a request", response.status_code)
        return response


def _message(response: httpx.Response, request_id: int) -> bytes:
    """The answer to one request, whether it came as plain JSON or as an event stream."""
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        # An event ends at a blank line, and may spread its data over several lines.
        text = response.content.decode().replace("\r\n", "\n")
        candidates = [
            "\n".join(
                line[5:].removeprefix(" ") for line in event.split("\n") if line.startswith("data:")
            ).encode()
            for event in text.split("\n\n")
        ]
    else:
        candidates = [response.content]
    for candidate in candidates:
        if not candidate.strip():
            continue
        data = json.loads(candidate)
        if isinstance(data, dict) and data.get("id") == request_id:
            return candidate
    raise RatballFormatError("no answer to the request")


def read_tool(message: bytes) -> dict[str, Any]:
    """What a tool returned. A tool that failed says so inside a normal answer."""
    data = json.loads(message)
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, dict):
        raise RatballFormatError("an error instead of a result")
    if result.get("isError"):
        raise RatballFormatError("a tool that failed")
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
