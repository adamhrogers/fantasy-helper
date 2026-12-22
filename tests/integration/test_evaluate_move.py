"""`evaluate_move` against Postgres (M4 A8, ADR 0050), through MCP and LangChain.

The world is test_stream_calls' streaming world: a daily-lineup points league with 3 adds a week,
on the morning of Thursday 2026-11-05 with Thursday's and Friday's games ahead. My team has A
(two games) and B and C (no games left, under replacement). Free agent I plays both days (+60.7
over B); Filler 1 has one big Thursday game. It lives in a database of its own, committed, because
the tool server opens its own sessions.
"""

import asyncio
import dataclasses
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, event, pool, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from fantasy_helper.domain.league import League
from fantasy_helper.facts.weekly import WeeklySheet, load_weekly
from fantasy_helper.mcp_server.client import connected_tools
from fantasy_helper.mcp_server.scope import ToolScope, load_scope
from fantasy_helper.mcp_server.server import MAX_RESULT_CHARS, MoveIn, ToolServer, build_server
from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine, normalize_url
from tests.integration.test_daily_recap import NOW
from tests.integration.test_stream_calls import player_id, streaming_world
from tests.integration.test_weekly_chart import FRI, THU

pytestmark = pytest.mark.db


@dataclass(frozen=True)
class Moves:
    engine: Engine
    owner: UUID
    league: UUID
    ids: dict[str, UUID]


@pytest.fixture(scope="module")
def world(database_url: str) -> Iterator[Moves]:
    base = make_url(normalize_url(database_url))
    name = f"{base.database}_moves"
    admin = make_engine(database_url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = base.set(database=name).render_as_string(hide_password=False)
    migrate.upgrade(url, "head")
    engine = make_engine(url, poolclass=pool.NullPool)
    try:
        with Session(engine) as s, s.begin():
            w = streaming_world(s)
            ids = {**w.players, **{n: player_id(s, n) for n in ("Filler 1", "Filler 2")}}
            found = Moves(engine, w.league.user_id, w.league.id, ids)
        yield found
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def scope_of(world: Moves) -> ToolScope:
    with Session(world.engine) as s, s.begin():
        return load_scope(s, world.owner)


def move(add: str, drop: str, day: str | None = None) -> dict[str, Any]:
    return {"add_id": add, "drop_id": drop, **({"day": day} if day else {})}


def calls(world: Moves, *args_list: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """Several evaluate_move calls on one server: each one's text and the statements it sent."""
    scope = scope_of(world)
    out: list[tuple[str, list[str]]] = []
    statements: list[str] = []

    def listen(_c: Any, _cur: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement)

    async def go() -> None:
        server = build_server(world.engine, scope, now=lambda: NOW)
        async with connected_tools(server) as tools:
            (tool,) = [t for t in tools if t.name == "evaluate_move"]
            for args in args_list:
                statements.clear()
                result = await tool.ainvoke(args)
                raw = "".join(b["text"] for b in result) if isinstance(result, list) else result
                out.append((str(raw), list(statements)))

    event.listen(world.engine, "before_cursor_execute", listen)
    try:
        asyncio.run(go())
    finally:
        event.remove(world.engine, "before_cursor_execute", listen)
    return out


def ok(world: Moves, *moves: dict[str, Any]) -> dict[str, Any]:
    ((raw, _),) = calls(world, {"moves": list(moves)})
    assert len(raw) <= MAX_RESULT_CHARS
    result: dict[str, Any] = json.loads(raw)
    return result


def test_the_engines_own_moves_get_the_engines_ids_and_gains(world: Moves) -> None:
    tools = ToolServer(world.engine, scope_of(world), now=lambda: NOW)
    loaded = tools.week(tools.league(None))
    assert loaded.scored is not None
    assert loaded.scored.moves
    for m in loaded.scored.moves:
        out = ok(world, move(str(m.add), str(m.drop)))
        (got,) = out["moves"]
        assert got["engine_move"] == m.id
        assert got["gain"] == round(m.gain, 1)
        assert got["games_added"] == m.games_added
        assert out["no_move_points"] == round(loaded.scored.no_move_points, 1)
    i, b = world.ids["I"], world.ids["B"]
    assert ok(world, move(str(i), str(b)))["moves"][0]["gain"] == 60.7  # hand-worked, see module


def test_two_moves_together_and_each_alone(world: Moves) -> None:
    ids = world.ids
    out = ok(world, move(str(ids["I"]), str(ids["B"])), move(str(ids["Filler 1"]), str(ids["C"])))
    each = [m["gain"] for m in out["moves"]]
    together = out["together"]["gain"]
    assert together > max(each)  # Filler 1 takes Thursday, I keeps Friday
    assert together < sum(each)  # but they share Thursday's slot
    assert out["adds"] == {"allowed": 3, "left": 3}
    assert out["warnings"] == []


def test_a_later_day_counts_only_the_adds_games_from_then(world: Moves) -> None:
    i, b = str(world.ids["I"]), str(world.ids["B"])
    today, friday = ok(world, move(i, b))["moves"][0], ok(world, move(i, b, FRI.isoformat()))
    assert friday["moves"][0]["day"] == FRI.isoformat()
    assert friday["moves"][0]["gain"] == pytest.approx(today["gain"] / 2, abs=0.1)
    assert friday["moves"][0]["engine_move"] is None  # the engine only plans moves made today
    assert ok(world, move(i, b, THU.isoformat()))["moves"][0] == today


@pytest.mark.parametrize(
    ("add", "drop", "day", "message"),
    [
        ("A", "B", None, "already on your team"),
        ("I", "Filler 2", None, "isn't on your team"),
        ("I", "B", "2026-11-04", "day must be from 2026-11-05"),
    ],
)
def test_impossible_moves_are_refused_with_a_reason(
    world: Moves, add: str, drop: str, day: str | None, message: str
) -> None:
    ((raw, _),) = calls(world, {"moves": [move(str(world.ids[add]), str(world.ids[drop]), day)]})
    assert message in raw


def test_the_week_loads_once_read_only_and_every_later_call_reads_nothing(world: Moves) -> None:
    i, b, c = (str(world.ids[n]) for n in ("I", "B", "C"))
    (first, firsts), (_, seconds) = calls(world, {"moves": [move(i, b)]}, {"moves": [move(i, c)]})
    assert json.loads(first)["moves"]
    assert firsts[0] == "SET TRANSACTION READ ONLY"
    assert all(s.lstrip().upper().startswith("SELECT") for s in firsts[1:]), firsts
    assert seconds == []  # the loaded week is reused


def test_dropping_a_player_the_engine_protects_is_scored_with_a_warning(world: Moves) -> None:
    # A without a season average yet (back from injury, a rookie) is never suggested as a drop.
    def no_average_for_a(session: Session, league: League, now: datetime) -> WeeklySheet:
        ws = load_weekly(session, league, now=now)
        players = tuple(
            dataclasses.replace(p, season_per_game=None) if p.player_id == world.ids["A"] else p
            for p in ws.mine.players
        )
        return dataclasses.replace(ws, mine=dataclasses.replace(ws.mine, players=players))

    tools = ToolServer(world.engine, scope_of(world), now=lambda: NOW, load_week=no_average_for_a)
    out = json.loads(tools.evaluate_move([MoveIn(add_id=str(world.ids["I"]),
                                                 drop_id=str(world.ids["A"]))], None))  # fmt: skip
    assert world.ids["A"] in tools.week(tools.league(None)).setup.keep
    assert out["moves"][0]["engine_move"] is None
    assert out["moves"][0]["gain"] < 0  # A plays both days for more than I
    assert any("never drops" in w for w in out["warnings"])
