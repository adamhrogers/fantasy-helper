"""`fh brain tools`: the read-only tool server (M4 A7, ADR 0049), by hand, with no model call.

With no arguments it lists the tools as the brain will see them, without touching the database.
With a tool's name (and its arguments as JSON) it runs that one tool on the owner's leagues, the
same way the brain will: through the in-process MCP client and LangChain. It prints the result,
how many statements reached the database and the result's size. Free: there's no model here.
The output names players and the league's teams, so it's for your own Terminal only.
"""

import asyncio
import json
from typing import Annotated, Any
from uuid import UUID

import typer
from sqlalchemy import Engine, event, pool
from sqlalchemy.orm import Session

from fantasy_helper.cli._common import fail
from fantasy_helper.config import get_settings
from fantasy_helper.mcp_server.client import connected_tools
from fantasy_helper.mcp_server.scope import ToolScope, load_scope
from fantasy_helper.mcp_server.server import build_server
from fantasy_helper.storage.db import make_engine
from fantasy_helper.storage.repositories import users

NO_USER = ToolScope(user_id=UUID(int=0))  # listing only: no leagues, no database


def _text(result: Any) -> str:
    """A LangChain MCP tool's output as text: a string, or a list of content blocks."""
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in result)
    return str(result)


def _pretty(raw: str) -> str:
    try:
        return json.dumps(json.loads(raw), indent=2, ensure_ascii=False)
    except ValueError:
        return raw  # a tool error is plain text


async def _list() -> None:
    async with connected_tools(build_server(None, NO_USER)) as tools:
        for tool in tools:
            typer.echo(f"{tool.name}")
            typer.echo(f"  {' '.join((tool.description or '').split())}")
            props = tool.args or {}
            for name, spec in props.items():
                kind = spec.get("type") or " | ".join(
                    str(o.get("type")) for o in spec.get("anyOf", [])
                )
                typer.echo(f"    {name}: {kind}")


async def _run(engine: Engine, scope: ToolScope, name: str, args: dict[str, Any]) -> str:
    async with connected_tools(build_server(engine, scope)) as tools:
        found = {t.name: t for t in tools}
        if name not in found:
            raise fail(f"no tool {name!r}; the tools are: {', '.join(found)}")
        return _text(await found[name].ainvoke(args))


def tools(
    name: Annotated[str | None, typer.Argument(help="A tool to run. Omit to list them.")] = None,
    args: Annotated[
        str, typer.Argument(help='The tool\'s arguments as JSON, e.g. \'{"names": ["jokic"]}\'')
    ] = "{}",
) -> None:
    """List the read-only tools, or run one on the owner's leagues with no model call. Reads
    only, in a read-only transaction per call. Free."""
    if name is None:
        asyncio.run(_list())
        return
    try:
        parsed = json.loads(args)
    except ValueError as exc:
        raise fail(f"the arguments aren't JSON: {exc}") from None
    if not isinstance(parsed, dict):
        raise fail("the arguments must be a JSON object")
    settings = get_settings()
    if settings.database_url is None:
        raise fail("DATABASE_URL is not set (see .env.example)")
    engine = make_engine(settings.database_url.get_secret_value(), poolclass=pool.NullPool)
    try:
        with Session(engine) as session, session.begin():
            owner = users.get_owner(session)
            if owner is None:
                raise fail("no user yet: run `fh league add` first")
            scope = load_scope(session, owner.id)
        statements: list[str] = []

        @event.listens_for(engine, "before_cursor_execute")
        def _count(_c: Any, _cur: Any, statement: str, *_rest: Any) -> None:
            statements.append(statement)

        raw = asyncio.run(_run(engine, scope, name, parsed))
    finally:
        engine.dispose()
    typer.echo(_pretty(raw))
    selects = sum(1 for s in statements if s.lstrip().upper().startswith("SELECT"))
    typer.echo(
        f"-- {selects} SELECT, {len(statements)} statements in all, {len(raw):,} characters",
        err=True,
    )
