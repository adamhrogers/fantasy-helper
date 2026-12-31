"""`fh serve` runs the phone app's API; `fh openapi` prints its schema (ADR 0029)."""

import json
from typing import Annotated
from uuid import UUID

import typer
from sqlalchemy import Engine

from fantasy_helper.api.app import create_app
from fantasy_helper.api.chat import ChatService
from fantasy_helper.config import Settings, get_settings
from fantasy_helper.domain.chat import ChatTurn
from fantasy_helper.observability.logs import get_logger

log = get_logger(__name__)


def chat_service(settings: Settings) -> ChatService | None:
    """The chat for the app, when it's switched on (ADR 0072). A missing key leaves it off and says
    so, rather than take the whole app down."""
    if not settings.chat_on:
        return None
    traced = settings.langsmith_api_key is not None and settings.langsmith_tracing
    if settings.anthropic_api_key is None or not traced:
        log.error("chat_off", reason="FH_CHAT is on, but Claude's key or LangSmith isn't set up")
        return None

    def answer(
        engine: Engine, *, message: str, turn_id: UUID, user_id: UUID, league_id: UUID
    ) -> ChatTurn:
        # Imported here: it brings LangGraph and the model client, which opening the app must not
        # wait for (ADR 0059).
        from fantasy_helper.cli import carter

        return carter.answer(
            carter.make_carter(settings), engine, message=message, turn_id=turn_id,
            user_id=user_id, league_id=league_id,
        )  # fmt: skip

    return ChatService(answer, settings.chat_day_limit_usd, settings.chat_month_limit_usd)


def serve(
    host: Annotated[str, typer.Option(help="Cloud Run needs every interface.")] = "0.0.0.0",  # noqa: S104 (a container's only interface; Cloud Run fronts it)
    port: Annotated[int, typer.Option(envvar="PORT", help="Cloud Run sets PORT.")] = 8080,
) -> None:
    """Run the API (uvicorn). Needs DATABASE_URL and FH_SUPABASE_URL."""
    import uvicorn  # not needed by the jobs, so it isn't imported for them

    settings = get_settings()
    if settings.supabase_url is None:
        typer.echo("✗ FH_SUPABASE_URL is not set: nobody could sign in", err=True)
        raise typer.Exit(code=1)
    # log_config=None: our own JSON logging (observability/logs.py) is already set up, and
    # uvicorn's access log would carry every URL.
    app = create_app(settings, chat=chat_service(settings))
    uvicorn.run(app, host=host, port=port, log_config=None, access_log=False)


def openapi() -> None:
    """Print the API's schema as JSON. `web/openapi.json` holds it, and a test checks they match."""
    typer.echo(json.dumps(create_app(get_settings()).openapi(), indent=2, sort_keys=True))
