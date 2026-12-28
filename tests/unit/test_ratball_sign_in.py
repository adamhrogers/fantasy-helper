"""Signing in to RatBall: what is asked for, and which answers are believed (ADR 0060)."""

import base64
import contextlib
import hashlib
import json
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener

import httpx
import pytest
from pydantic import SecretStr

from fantasy_helper.adapters import ratball
from fantasy_helper.adapters._http import make_client
from fantasy_helper.cli.ratball import SignInError, wait_for_code

DOCUMENT = Path(__file__).parents[2] / "oauth" / "ratball-client.json"


def test_the_public_document_says_what_the_code_sends() -> None:
    """RatBall reads this file from GitHub and refuses the sign-in when they differ."""
    document = json.loads(DOCUMENT.read_text())
    assert document["client_id"] == ratball.CLIENT_ID
    assert ratball.CLIENT_ID.endswith("/main/oauth/ratball-client.json")
    assert document["redirect_uris"] == [ratball.REDIRECT_URI]
    assert document["scope"] == ratball.SCOPE
    assert document["token_endpoint_auth_method"] == "none"  # noqa: S105


def test_each_sign_in_is_new_and_proves_itself() -> None:
    first, second = ratball.start_sign_in(), ratball.start_sign_in()
    assert first.state != second.state
    query = {k: v[0] for k, v in parse_qs(urlsplit(first.url).query).items()}
    digest = hashlib.sha256(first.verifier.get_secret_value().encode()).digest()
    assert query["code_challenge"] == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert query["code_challenge_method"] == "S256"
    assert query["state"] == first.state
    assert first.verifier.get_secret_value() not in first.url
    assert first.verifier.get_secret_value() not in repr(first)


def answering(status: int, body: object) -> httpx.Client:
    return make_client(transport=httpx.MockTransport(lambda _r: httpx.Response(status, json=body)))


def test_a_token_is_never_sent_on_to_another_address() -> None:
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(307, headers={"location": "https://elsewhere.example/"})

    client = make_client(transport=httpx.MockTransport(handler))
    with pytest.raises(ratball.RatballError):
        ratball.refresh(client, SecretStr("r"))
    with pytest.raises(ratball.RatballError):
        ratball.RatballMcp(client, SecretStr("a")).connect()
    assert asked == [ratball.TOKEN_URL, ratball.MCP_URL]


def test_only_a_refused_token_means_sign_in_again() -> None:
    with pytest.raises(ratball.RatballError) as ended:
        ratball.refresh(answering(400, {"error": "invalid_grant"}), SecretStr("r"))
    assert ended.value.status_code == 401
    with pytest.raises(ratball.RatballError) as other:
        ratball.refresh(answering(400, {"error": "invalid_request"}), SecretStr("r"))
    assert other.value.status_code == 400


def test_a_sign_in_that_cant_be_renewed_is_refused() -> None:
    with pytest.raises(ratball.RatballFormatError):
        ratball.finish_sign_in(
            answering(200, {"access_token": "a"}), "code", ratball.start_sign_in()
        )


def come_back(*answers: dict[str, str]) -> threading.Thread:
    """A browser that returns to this computer with each answer in turn."""
    opener = build_opener(ProxyHandler({}))

    def visit() -> None:
        for answer in answers:
            with contextlib.suppress(OSError):  # a refusal is a 404, which is the point
                opener.open(f"{ratball.REDIRECT_URI}?{urlencode(answer)}", timeout=5).read()

    thread = threading.Thread(target=visit)
    thread.start()
    return thread


def waited(sign_in: ratball.SignIn, *answers: dict[str, str]) -> str:
    threads: list[threading.Thread] = []
    try:
        return wait_for_code(sign_in, lambda _url: threads.append(come_back(*answers)), seconds=10)
    finally:
        for thread in threads:
            thread.join()


def test_which_answers_are_believed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ratball, "CALLBACK_PORT", 18765)
    monkeypatch.setattr(ratball, "REDIRECT_URI", "http://127.0.0.1:18765/callback")
    sign_in = ratball.start_sign_in()
    good = {"code": "right", "state": sign_in.state, "iss": ratball.ISSUER}
    # Somebody else's answer is passed over, and the wait goes on.
    assert waited(sign_in, good | {"state": "guess", "code": "wrong"}, good) == "right"
    with pytest.raises(SignInError, match="didn't come from RatBall"):
        waited(sign_in, good | {"iss": "https://elsewhere.example"})
    with pytest.raises(SignInError, match="didn't allow"):
        waited(sign_in, {"error": "access_denied", "state": sign_in.state, "iss": ratball.ISSUER})
