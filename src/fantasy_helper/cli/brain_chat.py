"""`fh brain chat`: talk with Carter in your own Terminal (ADR 0071).

PAID, and only for the owner: every message sends real players, news, league numbers, your words
and your takes to Anthropic and LangSmith. It says what is left of the chat's own limits and asks
once, with no as the default. Each message and answer is saved, and an add Carter calls is logged.
"""

import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import typer
from sqlalchemy import pool
from sqlalchemy.orm import Session

from fantasy_helper.brain.chat import ROLE
from fantasy_helper.brain.gateway import Gateway
from fantasy_helper.cli._common import fail, transaction
from fantasy_helper.cli.brain import make_gateway
from fantasy_helper.config import get_settings
from fantasy_helper.config.settings import role_model
from fantasy_helper.domain.chat import (
    MESSAGE_MAX,
    STAND_PAT,
    ChatQuestion,
    ChatTurn,
    SaidPart,
    TurnStatus,
)
from fantasy_helper.domain.league import League
from fantasy_helper.mcp_server.lookups import lookups
from fantasy_helper.mcp_server.scope import load_scope
from fantasy_helper.mcp_server.server import ToolServer
from fantasy_helper.observability.tracing import tracing_ready
from fantasy_helper.pipeline.chat import TURN_SECONDS, Carter, ChatLimits, ask, spend
from fantasy_helper.storage.db import make_engine
from fantasy_helper.storage.repositories import chat as turns
from fantasy_helper.storage.repositories import leagues, users

DONE = {"", "quit", "exit"}


def chat(
    league: Annotated[
        UUID | None, typer.Option(help="The league's id. Needed when you have more than one.")
    ] = None,
) -> None:
    """Talk with Carter about one league. PAID: run it in your own Terminal."""
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    if settings.anthropic_api_key is None:
        raise fail("FH_ANTHROPIC_API_KEY is not set (see .env.example)")
    if not tracing_ready(settings):
        raise fail(
            "LangSmith tracing is not set up: set LANGSMITH_API_KEY and LANGSMITH_TRACING=true"
        )
    url = settings.database_url.get_secret_value()
    limits = ChatLimits(settings.chat_day_limit_usd, settings.chat_month_limit_usd)
    role = role_model(settings, ROLE)
    with transaction(url) as session:
        owner = users.get_owner(session)
        if owner is None:
            raise fail("no user yet: run `fh league add` first")
        mine = _league(leagues.list_for_user(session, owner.id), league)
        scope = load_scope(session, owner.id)
        so_far = spend(session, owner.id, datetime.now(UTC))
    left = so_far.left(limits)
    typer.echo(f"league: {mine.name}   model: {role.model}   effort: {role.effort}")
    typer.echo(
        f"spent on the chat: ${so_far.today:.2f} of ${limits.day_usd:.2f} today, "
        f"${so_far.month:.2f} of ${limits.month_usd:.2f} this month"
    )
    if left <= 0:
        raise fail("the chat's limit is used up, so nothing was sent")
    typer.echo(
        f"Your messages, your takes on the players and this league's facts go to Anthropic and "
        f"LangSmith. It uses your key and costs real money: at most ${left:.2f} more today."
    )
    if not typer.confirm("Continue?", default=False):
        typer.echo("Nothing was sent.")
        raise typer.Exit(code=1)

    def gateway(room: Decimal) -> Gateway:
        return make_gateway(
            settings, role.effort, role=ROLE, limit=room, deadline=time.monotonic() + TURN_SECONDS
        )

    engine = make_engine(url, poolclass=pool.NullPool)
    try:
        look = lookups(ToolServer(engine, scope))
        typer.echo("Ask away. An empty line ends it.")
        while True:
            message = typer.prompt("\nyou", default="", show_default=False).strip()
            if message.lower() in DONE:
                return
            if len(message) > MESSAGE_MAX:
                typer.echo(f"That's too long: {MESSAGE_MAX:,} characters at most.")
                continue
            try:
                turn = ask(
                    message, turn_id=uuid.uuid4(), user_id=owner.id, league_id=mine.id,
                    carter_=Carter(role.model, role.effort, limits, gateway), look=look,
                    transaction=lambda: transaction(url),
                )  # fmt: skip
            except turns.BusyError:
                typer.echo("Another message of yours is still being answered. Try again soon.")
                continue
            with Session(engine) as session:
                now_spent = spend(session, owner.id, datetime.now(UTC))
                question = _question(session, turn)
            for line in told(turn, question):
                typer.echo(line)
            typer.echo(f"(${now_spent.today - so_far.today:.4f} so far in this sitting)")
    finally:
        engine.dispose()


def _league(mine: list[League], wanted: UUID | None) -> League:
    if wanted is None and len(mine) == 1:
        return mine[0]
    for league in mine:
        if league.id == wanted:
            return league
    raise fail(
        "pass --league with one of these: " + "; ".join(f"{lg.id} ({lg.name})" for lg in mine)
    )


def told(turn: ChatTurn, question: ChatQuestion | None) -> list[str]:
    """A finished turn as lines to read."""
    out: list[str] = []

    def part(label: str, said: SaidPart | None) -> None:
        if said is not None:
            out.append(f"{label}{said.text}")
            out.extend(f"    - {fact}" for fact in said.facts)

    def choice(picked: str | None, drop: str | None) -> str:
        if picked is None or question is None:
            return ""
        if picked == STAND_PAT:
            return "stand pat"
        names = [p.name for p in (question.player(picked), question.player(drop)) if p is not None]
        return " for ".join(names)

    if turn.own_call is not None:
        call = choice(turn.own_call.choice, turn.own_call.drop)
        out.append(f"\nBefore reading what you think: {call}".rstrip(": "))
        part("  ", turn.own_call.view)
    if turn.reply is not None:
        r = turn.reply
        out.append("")
        part("For: ", r.case_for)
        part("Against: ", r.case_against)
        part("Carter: ", r.answer)
        part("What changed: ", r.changed_because)
        call = choice(r.choice, r.drop)
        out.append(
            f"[call: {call or 'nothing to choose'}, {r.confidence.value} confidence, "
            f"agrees with you: {r.agrees.value.replace('_', ' ')}]"
        )
        if r.take is not None:
            out.append(f'[sounds like a take, not saved: "{r.take.text}"]')
    if turn.note is not None:
        out.append(f"\nCarter: {turn.note}")
    if turn.status is TurnStatus.FACTS_ONLY and question is not None:
        out.extend(f"    - {fact.text}" for fact in question.facts)
    return out


def _question(session: Session, turn: ChatTurn) -> ChatQuestion | None:
    """The question the turn answered, which an earlier turn of its subject may hold."""
    return turn.question or turns.latest_question(session, turn.user_id, turn.topic_id)
