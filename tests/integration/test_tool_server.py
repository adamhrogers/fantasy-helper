"""The read-only tool server (M4 A7, ADR 0049), against a real Postgres.

Every tool is called the way the brain will call it: through the in-process MCP client and
LangChain. Each call must make exactly one SELECT (besides the read-only marker), stay under the
size cap, answer only for the scope's leagues and be unable to write.

The tools open their own sessions, so they only see committed rows; and the registry can't be
emptied (a trigger refuses DELETE). So this module seeds a throwaway database once and drops it.
"""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, func, pool, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from fantasy_helper.brain.draft import made_up_weekly_sheet
from fantasy_helper.cli.main import app
from fantasy_helper.domain.league import (
    CategoryRule,
    LeagueRules,
    LineupMode,
    RosterSlot,
    ScoringRules,
    ScoringType,
)
from fantasy_helper.domain.player import Position
from fantasy_helper.domain.records import RulesRecord
from fantasy_helper.domain.stats import Stat
from fantasy_helper.domain.users import Role, User
from fantasy_helper.engine.scoring import game_points
from fantasy_helper.mcp_server.client import connected_tools
from fantasy_helper.mcp_server.scope import ToolScope, load_scope
from fantasy_helper.mcp_server.server import (
    MAX_RESULT_CHARS,
    RECENT_GAMES,
    TOOL_NAMES,
    ToolServer,
    build_server,
)
from fantasy_helper.storage import migrate
from fantasy_helper.storage.db import make_engine, normalize_url
from fantasy_helper.storage.repositories import league_data, leagues, read_models, users
from fantasy_helper.storage.repositories import recommendations as registry
from fantasy_helper.storage.tables import (
    InjuryObservationRow,
    LeaguePlayerValueRow,
    NbaGameRow,
    PlayerGameStatRow,
    PlayerRow,
    RecommendationRow,
    RosterEntryRow,
    TeamRow,
)
from tests.unit.test_domain import make_recommendation

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)
OLD_DAY, TODAY = date(2026, 12, 6), date(2026, 12, 7)
POINTS = ScoringRules(
    scoring_type=ScoringType.POINTS, weights={Stat.POINTS: 1, Stat.REBOUNDS: 1.2, Stat.ASSISTS: 1.5}
)
CATEGORIES = ScoringRules(
    scoring_type=ScoringType.CATEGORIES,
    categories=(
        CategoryRule(name="PTS", stat=Stat.POINTS),
        CategoryRule(name="FG%", ratio_of=(Stat.FIELD_GOALS_MADE, Stat.FIELD_GOALS_ATTEMPTED)),
    ),
)


def rules(scoring: ScoringRules) -> LeagueRules:
    return LeagueRules(
        team_count=10, scoring=scoring, lineup_mode=LineupMode.DAILY,
        roster_slots=(RosterSlot(slot="C", count=1, eligible_positions=(Position.C,)),),
    )  # fmt: skip


@dataclass(frozen=True)
class World:
    url: str
    engine: Engine
    owner: UUID
    points: UUID  # the owner's points league
    categories: UUID  # the owner's categories league
    stranger: UUID  # someone else's league
    players: dict[str, UUID]
    lines: list[dict[str, float]]  # the star's box scores, newest first


@pytest.fixture(scope="module")
def world(database_url: str) -> Iterator[World]:
    base = make_url(normalize_url(database_url))
    name = f"{base.database}_tools"
    admin = make_engine(database_url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = base.set(database=name).render_as_string(hide_password=False)
    migrate.upgrade(url, "head")
    engine = make_engine(url, poolclass=pool.NullPool)
    try:
        yield seed(url, engine)
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def seed(url: str, engine: Engine) -> World:
    from fantasy_helper.domain.league import League, Platform

    with Session(engine) as s, s.begin():
        owner = users.create(s, User(email="owner@example.com", display_name="Owner",
                                     timezone="America/New_York", role=Role.OWNER))  # fmt: skip
        other = users.create(s, User(email="other@example.com", display_name="Other",
                                     timezone="America/New_York", role=Role.BETA))  # fmt: skip

        def league(user: UUID, ext: str, scoring: ScoringRules) -> UUID:
            lg, _ = leagues.upsert(s, League(user_id=user, platform=Platform.ESPN, external_id=ext,
                                             season=2027, name=f"League {ext}",
                                             my_team_external_id="1"))  # fmt: skip
            league_data.save_rules(s, lg.id, RulesRecord(rules=rules(scoring)), NOW)
            return lg.id

        points = league(owner.id, "p", POINTS)
        cats = league(owner.id, "c", CATEGORIES)
        stranger = league(other.id, "s", POINTS)

        ids: dict[str, UUID] = {}
        for full, team, pos in (
            ("Nikola Jokić", "DEN", ["C"]), ("P.J. Washington Jr.", "DAL", ["PF"]),
            ("Jalen Free", "BOS", ["PG"]), ("Rival Guy", "NYK", ["SF"]),
            ("Picked Up", "MIA", ["C"]), ("Hidden Gem", "UTA", ["C"]),
        ):  # fmt: skip
            ids[full] = uuid4()
            s.add(PlayerRow(id=ids[full], full_name=full, nba_team=team, positions=pos))
        s.flush()
        for ext, team_name in (("1", "My Team"), ("2", "Rival Team")):
            s.add(TeamRow(id=uuid4(), league_id=points, external_id=ext, name=team_name))
        for day, team, who in (
            (OLD_DAY, "1", "P.J. Washington Jr."),  # dropped since
            (TODAY, "1", "Nikola Jokić"), (TODAY, "2", "Rival Guy"),
            (TODAY, "2", "Picked Up"),  # picked up after the weekly run valued him
        ):  # fmt: skip
            s.add(RosterEntryRow(id=uuid4(), league_id=points, as_of=day, team_external_id=team,
                                 player_id=ids[who], slot="BE"))  # fmt: skip
        values: tuple[tuple[str, str | None, str, float, int], ...] = (
            ("Nikola Jokić", "1", "C", 55.04, 3), ("Jalen Free", None, "FA", 30.0, 4),
            ("Picked Up", None, "FA", 40.0, 4), ("Hidden Gem", None, "FA", 20.0, 2),
            ("Rival Guy", "2", "BE", 25.0, 2),  # the weekly run values rivals too (ADR 0051)
        )  # fmt: skip
        for who, holder, slot, per_game, games in values:
            s.add(LeaguePlayerValueRow(
                league_id=points, player_id=ids[who], as_of=NOW, team_external_id=holder, slot=slot,
                games_left=games, startable_left=games if holder else 0, per_game=per_game,
                value_over_replacement=12.3 if holder else None,
            ))  # fmt: skip
        for status, at in (("OUT", NOW - timedelta(days=2)), ("ACTIVE", NOW - timedelta(hours=3))):
            s.add(InjuryObservationRow(player_id=ids["Nikola Jokić"], provider="espn",
                                       status=status, note="x" * 300, observed_at=at))  # fmt: skip
        lines: list[dict[str, float]] = []
        for n in range(7):  # the newest first; the third newest he sat out
            day = TODAY - timedelta(days=n + 1)
            gid = uuid4()
            s.add(NbaGameRow(id=gid, season=2027, espn_game_id=f"g{n}", scoring_period=40 - n,
                             tip_utc=datetime.combine(day, datetime.min.time(), UTC),
                             home_team="DEN", away_team="LAL"))  # fmt: skip
            s.flush()
            played = n != 2
            line = {"pts": 20.0 + n, "reb": 10.0, "ast": 8.0, "fgm": 9.0, "fga": 16.0,
                    "minutes": 35.0} if played else {}  # fmt: skip
            s.add(PlayerGameStatRow(player_id=ids["Nikola Jokić"], game_id=gid, season=2027,
                                    game_date=day, scoring_period=40 - n, team="DEN",
                                    played=played, **line))  # fmt: skip
            lines.append(line)
        sheet = made_up_weekly_sheet().model_copy(update={"id": uuid4(), "league_id": points})
        read_models.save_fact_sheet(s, sheet)
        for i, (lg, shadow) in enumerate(((points, False), (points, True), (stranger, False))):
            rec = make_recommendation(
                league_id=lg, user_id=owner.id if lg == points else other.id,
                created_at=NOW - timedelta(hours=i), first_tip_utc=NOW + timedelta(hours=7),
                is_shadow=shadow,
            )  # fmt: skip
            registry.record(s, rec, f"key-{i}")
    return World(url, engine, owner.id, points, cats, stranger, ids, lines)


def scope_of(world: World) -> ToolScope:
    with Session(world.engine) as s, s.begin():
        return load_scope(s, world.owner)


def call(world: World, tool: str, args: dict[str, Any]) -> tuple[str, list[str]]:
    """One tool call through MCP and LangChain; its text and every statement it sent."""
    statements: list[str] = []

    def listen(_c: Any, _cur: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement)

    scope = scope_of(world)
    event.listen(world.engine, "before_cursor_execute", listen)
    try:

        async def go() -> str:
            async with connected_tools(build_server(world.engine, scope)) as tools:
                (found,) = [t for t in tools if t.name == tool]
                result = await found.ainvoke(args)
                if isinstance(result, list):
                    return "".join(b["text"] for b in result)
                return str(result)

        return asyncio.run(go()), statements
    finally:
        event.remove(world.engine, "before_cursor_execute", listen)


def ok(world: World, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    raw, statements = call(world, tool, args)
    selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    others = [s for s in statements if s not in selects]
    assert len(selects) == 1, statements
    assert others == ["SET TRANSACTION READ ONLY"], others
    assert len(raw) <= MAX_RESULT_CHARS
    result: dict[str, Any] = json.loads(raw)
    return result


def test_the_server_has_exactly_the_eight_read_only_tools() -> None:
    server = build_server(None, ToolScope(user_id=uuid4()))
    tools = asyncio.run(server.list_tools())
    assert tuple(t.name for t in tools) == TOOL_NAMES
    assert all(t.annotations and t.annotations.readOnlyHint for t in tools)


def test_search_matches_names_without_accents_or_suffixes(world: World) -> None:
    out = ok(world, "search_players", {"names": ["jokic", "pj washington", "nobody at all"]})
    jokic, pj, nobody = out["results"]
    assert jokic["matches"][0] == {
        "id": str(world.players["Nikola Jokić"]), "name": "Nikola Jokić", "team": "DEN",
        "pos": ["C"],
    }  # fmt: skip
    assert pj["matches"][0]["id"] == str(world.players["P.J. Washington Jr."])
    assert nobody["matches"] == []


def test_player_cards_in_one_query(world: World) -> None:
    p = world.players
    wanted = ["Nikola Jokić", "Rival Guy", "P.J. Washington Jr."]
    unknown = str(uuid4())
    out = ok(world, "get_player_cards", {
        "player_ids": [str(p[n]) for n in wanted] + [unknown], "league_id": str(world.points),
    })  # fmt: skip
    jokic, rival, pj = out["players"]
    assert out["unknown_ids"] == [unknown]

    assert jokic["held_by"] == "yours"
    assert jokic["injury"]["status"] == "ACTIVE"  # the newest report
    assert len(jokic["injury"]["note"]) <= 120
    assert jokic["this_week"]["per_game"] == 55.0
    assert jokic["this_week"]["games_left"] == 3
    assert len(jokic["recent"]) == RECENT_GAMES
    first = jokic["recent"][0]
    stats = {Stat.POINTS: 20.0, Stat.REBOUNDS: 10.0, Stat.ASSISTS: 8.0}
    assert first["points"] == round(game_points(stats, POINTS), 1)
    assert first["min"] == 35
    assert jokic["recent"][2] == {"date": (TODAY - timedelta(days=3)).isoformat(), "played": False}

    assert rival["held_by"] == "Rival Team"
    assert rival["this_week"]["per_game"] == 25.0  # rivals are valued too (ADR 0051)
    assert rival["this_week"]["games_left"] == 2
    assert pj["held_by"] == "free agent"  # on an older roster only
    assert pj["recent"] == []


def test_a_categories_league_shows_its_category_stats_not_points(world: World) -> None:
    out = ok(world, "get_player_cards", {
        "player_ids": [str(world.players["Nikola Jokić"])], "league_id": str(world.categories),
    })  # fmt: skip
    game = out["players"][0]["recent"][0]
    assert "points" not in game
    assert game["stats"] == {"pts": 20.0, "fgm": 9.0, "fga": 16.0}


def test_free_agents_leave_out_anyone_picked_up_since_the_weekly_run(world: World) -> None:
    out = ok(world, "get_free_agents", {"league_id": str(world.points)})
    names = [fa["name"] for fa in out["free_agents"]]
    # By points over the games left; a rival's row (Rival Guy) is never a free agent.
    assert names == ["Jalen Free", "Hidden Gem"]
    centers = ok(world, "get_free_agents", {"league_id": str(world.points), "position": "C"})
    assert [fa["name"] for fa in centers["free_agents"]] == ["Hidden Gem"]
    one = ok(world, "get_free_agents", {"league_id": str(world.points), "limit": 1})
    assert len(one["free_agents"]) == 1


def test_league_context_reads_the_saved_weekly_sheet(world: World) -> None:
    out = ok(world, "get_league_context", {"league_id": str(world.points)})
    sheet = made_up_weekly_sheet()
    assert out["scoring"]["points_per_stat"] == {"pts": 1.0, "reb": 1.2, "ast": 1.5}
    assert out["week"]["week"] == sheet.week
    assert [m["add"] for m in out["week"]["engine_moves"]] == [m.add_name for m in sheet.moves]
    assert len(out["week"]["my_players"]) == len(sheet.my_players)


def test_call_history_is_this_leagues_and_never_shadow_calls(world: World) -> None:
    out = ok(world, "get_call_history", {"league_id": str(world.points)})
    assert len(out["calls"]) == 1
    assert out["calls"][0]["by"] == "baseline"


def test_no_league_id_lists_the_owners_leagues_and_nobody_elses(world: World) -> None:
    raw, statements = call(world, "get_league_context", {})
    listed = {lg["id"] for lg in json.loads(raw)["leagues"]}
    assert listed == {str(world.points), str(world.categories)}
    assert statements == []  # the scope already holds them


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(lambda w: {"league_id": str(w.stranger)}, id="someone else's league"),
        pytest.param(lambda w: {"league_id": "not-an-id"}, id="not an id"),
        pytest.param(lambda w: {}, id="ambiguous with two leagues"),
    ],
)
def test_a_league_outside_the_scope_is_refused_before_any_query(world: World, args: Any) -> None:
    raw, statements = call(world, "get_call_history", args(world))
    assert "league_id" in raw
    assert str(world.stranger) not in raw
    assert statements == []


def test_too_many_ids_are_refused(world: World) -> None:
    raw, statements = call(world, "get_player_cards", {
        "player_ids": [str(uuid4()) for _ in range(16)], "league_id": str(world.points),
    })  # fmt: skip
    assert "1 to 15" in raw
    assert statements == []


def test_a_tool_read_cannot_write(world: World) -> None:
    tools = ToolServer(world.engine, scope_of(world))

    def counts() -> int:
        with Session(world.engine) as s:
            return s.scalar(select(func.count()).select_from(RecommendationRow)) or 0

    before = counts()
    with pytest.raises(DBAPIError, match="read-only transaction"):
        tools.read(lambda s: s.execute(text("UPDATE players SET nba_team = 'XXX'")))
    assert counts() == before


def test_fh_brain_tools_runs_one_tool_on_the_owners_leagues(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", world.url)
    result = CliRunner().invoke(app, ["brain", "tools", "search_players", '{"names": ["jokic"]}'])
    assert result.exit_code == 0, result.output
    assert "Nikola Jokić" in result.output
    assert "1 SELECT" in result.output
