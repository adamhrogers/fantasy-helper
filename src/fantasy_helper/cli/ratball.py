"""`fh league ratball`: connect your RatBall account, so its projections are saved each day
(ADR 0060). You sign in on RatBall's own page; the app only ever sees the token RatBall sends back
to this computer, and stores it encrypted."""

import hmac
import time
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Annotated
from urllib.parse import parse_qs, urlsplit

import httpx
import typer

from fantasy_helper.adapters import ratball
from fantasy_helper.adapters._http import make_client
from fantasy_helper.cli._common import fail, require_db_and_key, transaction
from fantasy_helper.config import get_settings
from fantasy_helper.storage.repositories import credentials, users

WAIT_SECONDS = 300.0
READ_SECONDS = 10.0


class SignInError(Exception):
    """The browser came back without a usable answer. Safe to show."""


def connect(
    disconnect: Annotated[
        bool,
        typer.Option("--disconnect", help="Forget the sign-in and stop the daily save."),
    ] = False,
) -> None:
    """Connect RatBall: sign in on its site, and its projections are saved every morning."""
    url, key = require_db_and_key(get_settings())
    with transaction(url) as session:
        owner = users.get_owner(session)
        if owner is None:
            raise fail("no user yet: run `fh league add` first")
        if disconnect:
            found = credentials.remove_ratball(session, owner.id)
            typer.echo(
                "✓ RatBall disconnected. Also remove Fantasy Helper on your RatBall Profile page."
                if found
                else "RatBall wasn't connected."
            )
            return
    sign_in = ratball.start_sign_in()
    try:
        code = wait_for_code(sign_in, _open_browser)
        with make_client() as client:
            access, renewable = ratball.finish_sign_in(client, code, sign_in)
            with transaction(url) as session:  # saved before it's tried: it works only once
                credentials.save_ratball(session, owner.id, renewable, key)
            ratball.RatballMcp(client, access).connect()
    except SignInError as exc:
        raise fail(str(exc)) from exc
    except OSError as exc:
        raise fail(
            f"port {ratball.CALLBACK_PORT} is in use; close what uses it, then retry"
        ) from exc
    except (
        ratball.RatballError, ratball.RatballToolError, ratball.RatballFormatError,
        httpx.HTTPError, ValueError,
    ) as exc:  # fmt: skip
        raise fail(f"RatBall's sign-in didn't work ({type(exc).__name__}); try again") from exc
    typer.echo("✓ RatBall is connected. Its projections are saved after each morning's reports.")


def _open_browser(url: str) -> None:
    typer.echo("Opening RatBall in your browser. Sign in there and click Allow.")
    typer.echo(f"If it didn't open, paste this address:\n{url}")
    webbrowser.open(url)


def wait_for_code(
    sign_in: ratball.SignIn, open_browser: Callable[[str], None], *, seconds: float = WAIT_SECONDS
) -> str:
    """Listen on this computer only until RatBall sends the browser back with a code. A request
    without this sign-in's own state is somebody else's: it is refused, and the wait goes on."""
    answers: list[dict[str, str]] = []

    class Callback(BaseHTTPRequestHandler):
        timeout = READ_SECONDS  # a connection that sends nothing can't hold up the real one

        def do_GET(self) -> None:
            parts = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            ours = parts.path == "/callback" and hmac.compare_digest(
                query.get("state", "").encode(), sign_in.state.encode()
            )
            if ours:
                answers.append(query)
            page = (
                b"You can close this page and go back to the Terminal."
                if ours
                else b"Nothing to see here."
            )
            self.send_response(200 if ours else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, format: str, *args: object) -> None:
            """Silent: the address holds the code."""

    with HTTPServer(("127.0.0.1", ratball.CALLBACK_PORT), Callback) as server:
        server.timeout = 1.0
        open_browser(sign_in.url)
        deadline = time.monotonic() + seconds
        while not answers:
            if time.monotonic() > deadline:
                raise SignInError("no answer from RatBall in five minutes; try again")
            server.handle_request()
    answer = answers[0]
    # RatBall says who is answering, so another site's code can't be passed off as its own.
    if answer.get("iss") != ratball.ISSUER:
        raise SignInError("the answer didn't come from RatBall; nothing was saved")
    if not answer.get("code"):
        raise SignInError("RatBall didn't allow the connection; nothing was saved")
    return answer["code"]
