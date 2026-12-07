"""The read-only tool server (M4 A7, ADR 0049): one FastMCP server over our own read models.

Five tools, few and coarse because every tool call costs a model round trip (architecture §7.4,
ADR 0020): `search_players`, `get_player_cards`, `get_league_context`, `get_free_agents` and
`get_call_history`. Each one:

- runs inside a read-only transaction (`SET TRANSACTION READ ONLY`), so Postgres refuses any
  write, and makes exactly one SELECT (`storage.repositories.tool_reads`);
- answers only for the user and leagues in its `ToolScope`, which code sets; a model can't widen it;
- returns compact JSON of at most `MAX_RESULT_CHARS`, trimming its longest list (and saying so)
  rather than going over.

Every number in a result comes from the database or the engine, never from a model (rule 1). The
server runs in-process: `mcp_server.client.connected_tools` hands its tools to LangChain, and
`cli` or `api` passes them to the brain, which never imports this package.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar
from uuid import UUID

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from fantasy_helper.domain.facts import FactSheet
from fantasy_helper.domain.league import LeagueRules, ScoringType
from fantasy_helper.domain.stats import Stat, StatLine
from fantasy_helper.engine.scoring import game_points
from fantasy_helper.identity.names import normalize_name
from fantasy_helper.mcp_server.scope import LeagueScope, ToolScope
from fantasy_helper.storage.repositories import tool_reads
from fantasy_helper.storage.repositories.tool_reads import (
    Injury,
    LeagueValue,
    PlayerCardRow,
    PlayerName,
)

SERVER_NAME = "fantasy-helper"
TOOL_NAMES = (
    "search_players",
    "get_player_cards",
    "get_league_context",
    "get_free_agents",
    "get_call_history",
)
MAX_RESULT_CHARS = 8_000  # about 2K tokens: a tool result never crowds out the conversation
MAX_NAMES = 10
MATCHES_PER_NAME = 5
MAX_CARDS = 15
RECENT_GAMES = 5
MAX_FREE_AGENTS = 25
MAX_CALLS = 30
CONTEXT_FREE_AGENTS = 5
NOTE_CHARS = 120  # injury notes are provider text: kept short

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)

T = TypeVar("T")

Position = Literal["PG", "SG", "SF", "PF", "C"]


def _r(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _when(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="minutes")


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)


def capped(payload: dict[str, Any]) -> str:
    """Compact JSON of at most MAX_RESULT_CHARS: while it's too long, the longest list loses its
    last item and the result says `"truncated": true`. Lists are ordered best or newest first,
    so what's dropped matters least."""
    out = _dump(payload)
    while len(out) > MAX_RESULT_CHARS:
        lists = [(len(v), k) for k, v in payload.items() if isinstance(v, list) and v]
        if not lists:
            raise ToolError("the result is too large to return")
        _, key = max(lists)
        payload = {**payload, key: payload[key][:-1], "truncated": True}
        out = _dump(payload)
    return out


def _injury(injury: Injury | None) -> dict[str, Any] | None:
    if injury is None:
        return None
    note = injury.note
    if note is not None and len(note) > NOTE_CHARS:
        note = note[: NOTE_CHARS - 1] + "…"
    return {"status": injury.status, "note": note, "since": _when(injury.observed_at)}


def _value(value: LeagueValue | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "games_left": value.games_left,
        "startable_left": value.startable_left,
        "per_game": _r(value.per_game),
        "value_over_replacement": _r(value.value_over_replacement),
        "as_of": _when(value.as_of),
    }


def _category_stats(rules: LeagueRules) -> list[Stat]:
    stats: list[Stat] = []
    for cat in rules.scoring.categories:
        for stat in (cat.stat, *(cat.ratio_of or ())):
            if stat is not None and stat not in stats:
                stats.append(stat)
    return stats


def _game(game: tool_reads.RecentGame, rules: LeagueRules | None) -> dict[str, Any]:
    """One box score in this league's terms: league points in a points league, the league's
    category stats in a categories league (rule 9: scoring comes from the league's settings)."""
    out: dict[str, Any] = {"date": game.game_date.isoformat(), "played": game.played}
    if not game.played:
        return out
    line: StatLine = game.line
    if Stat.MINUTES in line:
        out["min"] = round(line[Stat.MINUTES])
    if rules is None:
        return out
    if rules.scoring.scoring_type is ScoringType.POINTS:
        out["points"] = _r(game_points(line, rules.scoring))
    else:
        out["stats"] = {s.value: _r(line[s]) for s in _category_stats(rules) if s in line}
    return out


def _player(p: PlayerName) -> dict[str, Any]:
    return {"id": str(p.id), "name": p.full_name, "team": p.nba_team, "pos": list(p.positions)}


def _matches(query: str, names: list[PlayerName]) -> list[PlayerName]:
    """Best first: the same normalized name, then every word of the query starting a word of the
    name ("jokic", "nik jok"), then the query inside the name."""
    q = normalize_name(query)
    if not q:
        return []
    q_words = q.split()
    ranked: list[tuple[int, str, PlayerName]] = []
    for p in names:
        n = normalize_name(p.full_name)
        words = n.split()
        if n == q:
            rank = 0
        elif all(any(w.startswith(qw) for w in words) for qw in q_words):
            rank = 1
        elif q in n:
            rank = 2
        else:
            continue
        ranked.append((rank, n, p))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [p for _, _, p in ranked[:MATCHES_PER_NAME]]


def _card(row: PlayerCardRow, league: LeagueScope) -> dict[str, Any]:
    if row.team_external_id is None:
        holder = "free agent"
    elif row.team_external_id == league.my_team_external_id:
        holder = "yours"
    else:
        holder = row.team_name or "another team"
    return {
        **_player(row.player),
        "held_by": holder,
        "slot": row.roster_slot,
        "injury": _injury(row.injury),
        "this_week": _value(row.value),
        "recent": [_game(g, league.rules) for g in row.recent],
    }


def _scoring(rules: LeagueRules | None) -> dict[str, Any] | None:
    if rules is None:
        return None
    scoring = rules.scoring
    if scoring.scoring_type is ScoringType.POINTS:
        return {
            "type": "points",
            "points_per_stat": {s.value: w for s, w in scoring.weights.items() if w},
            "bonuses": [
                {"stat": b.stat.value, "at_least": b.threshold, "points": b.points}
                for b in scoring.bonuses
            ],
        }
    return {"type": "categories", "categories": [c.name for c in scoring.categories]}


def _rules(rules: LeagueRules | None) -> dict[str, Any] | None:
    if rules is None:
        return None
    limits = rules.acquisition_limits
    return {
        "teams": rules.team_count,
        "lineup": rules.lineup_mode.value,
        "slots": [
            {"slot": s.slot, "count": s.count, "starting": s.starting} for s in rules.roster_slots
        ],
        "adds_per_season": limits.per_season,
        "adds_per_matchup": limits.per_matchup,
    }


def _sheet(as_of: datetime, data: dict[str, Any]) -> dict[str, Any]:
    sheet = FactSheet.model_validate({k: v for k, v in data.items() if k != "content_hash"})
    m = sheet.matchup
    return {
        "week": sheet.week,
        "from_day": sheet.from_day.isoformat(),
        "as_of": _when(as_of),
        "my_games_left": sheet.games,
        "my_startable_left": sheet.startable,
        "adds": None
        if sheet.adds is None
        else {"allowed": sheet.adds.allowed, "left": sheet.adds.left},
        "matchup": None
        if m is None
        else {
            "opponent": m.opponent,
            "my_expected": _r(m.my_points),
            "their_expected": _r(m.their_points),
            "my_banked": _r(m.my_banked),
            "their_banked": _r(m.their_banked),
            "win_probability": None if m.win_probability is None else round(m.win_probability, 2),
        },
        "my_players": [
            {
                "id": str(p.player_id),
                "name": p.name,
                "team": p.nba_team,
                "slot": p.slot,
                "games_left": p.games,
                "startable_left": p.started,
                "per_game": _r(p.per_game),
            }
            for p in sheet.my_players
        ],
        "engine_moves": [
            {
                "add": mv.add_name,
                "add_id": str(mv.add),
                "drop": mv.drop_name,
                "drop_id": str(mv.drop),
                "gain": _r(mv.gain),
                "games_added": mv.games_added,
            }
            for mv in sheet.moves
        ],
        "top_free_agents": [
            {
                "id": str(p.player_id),
                "name": p.name,
                "team": p.nba_team,
                "games_left": p.games,
                "per_game": _r(p.per_game),
            }
            for p in sheet.free_agents[:CONTEXT_FREE_AGENTS]
        ],
    }


class ToolServer:
    """The tools' bodies, bound to one database engine and one scope. `build_server` registers
    them on a FastMCP server; tests may call them directly."""

    def __init__(self, engine: Engine | None, scope: ToolScope) -> None:
        self._engine = engine
        self.scope = scope

    # -------------------------------------------------------------------------------- plumbing

    def read(self, fn: Callable[[Session], T]) -> T:
        """Run one read in a read-only transaction of its own, rolled back at the end."""
        if self._engine is None:
            raise ToolError("no database: this server was built only to list its tools")
        with Session(self._engine) as session, session.begin():
            # First, so every statement in this transaction runs read-only: Postgres refuses writes.
            session.execute(text("SET TRANSACTION READ ONLY"))
            try:
                return fn(session)
            finally:
                session.rollback()

    def league(self, league_id: str | None) -> LeagueScope:
        """The league a call names, if it is one of the scope's; or the only one, if it names
        none. Anything else is refused before a query is made."""
        if league_id is None:
            if len(self.scope.leagues) == 1:
                return next(iter(self.scope.leagues.values()))
            raise ToolError(f"pass league_id, one of: {self._league_ids()}")
        try:
            wanted = UUID(league_id)
        except ValueError as exc:
            raise ToolError(f"league_id must be one of: {self._league_ids()}") from exc
        found = self.scope.leagues.get(wanted)
        if found is None:
            raise ToolError(f"no such league; league_id must be one of: {self._league_ids()}")
        return found

    def _league_ids(self) -> str:
        return ", ".join(str(i) for i in self.scope.leagues) or "(none)"

    def _leagues(self) -> list[dict[str, Any]]:
        return [
            {
                "id": str(lg.id),
                "name": lg.name,
                "platform": lg.platform,
                "format": None if lg.rules is None else lg.rules.format.value,
            }
            for lg in self.scope.leagues.values()
        ]

    # ----------------------------------------------------------------------------------- tools

    def search_players(self, names: list[str]) -> str:
        if not names or len(names) > MAX_NAMES:
            raise ToolError(f"pass 1 to {MAX_NAMES} names")
        everyone = self.read(tool_reads.all_player_names)
        return capped(
            {
                "results": [
                    {"query": q, "matches": [_player(p) for p in _matches(q, everyone)]}
                    for q in names
                ]
            }
        )

    def get_player_cards(self, player_ids: list[str], league_id: str | None) -> str:
        league = self.league(league_id)
        if not player_ids or len(player_ids) > MAX_CARDS:
            raise ToolError(f"pass 1 to {MAX_CARDS} player ids")
        try:
            ids = list(dict.fromkeys(UUID(p) for p in player_ids))
        except ValueError as exc:
            raise ToolError("player ids come from search_players") from exc
        rows = self.read(
            lambda s: tool_reads.player_cards(s, league.id, ids, recent_games=RECENT_GAMES)
        )
        found = {r.player.id for r in rows}
        return capped(
            {
                "league_id": str(league.id),
                "players": [_card(r, league) for r in rows],
                "unknown_ids": [str(i) for i in ids if i not in found],
            }
        )

    def get_league_context(self, league_id: str | None) -> str:
        if league_id is None and len(self.scope.leagues) != 1:
            return capped({"leagues": self._leagues()})
        league = self.league(league_id)
        saved = self.read(lambda s: tool_reads.latest_weekly_sheet(s, league.id))
        return capped(
            {
                "league": {
                    "id": str(league.id),
                    "name": league.name,
                    "platform": league.platform,
                    "settings_version": league.settings_version,
                },
                "scoring": _scoring(league.rules),
                "rules": _rules(league.rules),
                "week": None if saved is None else _sheet(*saved),
            }
        )

    def get_free_agents(self, league_id: str | None, position: Position | None, limit: int) -> str:
        league = self.league(league_id)
        rows = self.read(
            lambda s: tool_reads.free_agents(s, league.id, position=position, limit=limit)
        )
        return capped(
            {
                "league_id": str(league.id),
                "free_agents": [
                    {**_player(r.player), "injury": _injury(r.injury), "this_week": _value(r.value)}
                    for r in rows
                ],
            }
        )

    def get_call_history(self, league_id: str | None, call_type: str | None, limit: int) -> str:
        league = self.league(league_id)
        rows = self.read(
            lambda s: tool_reads.call_history(s, league.id, call_type=call_type, limit=limit)
        )
        return capped(
            {
                "league_id": str(league.id),
                "calls": [
                    {
                        "id": str(c.id),
                        "made_at": _when(c.created_at),
                        "type": c.call_type,
                        "claim": c.claim.get("text"),
                        "moves": c.claim.get("moves", []),
                        "expected_value": _r(c.expected_value),
                        "by": c.agent_setup,
                        "first_tip": _when(c.first_tip_utc),
                    }
                    for c in rows
                ],
            }
        )


def build_server(engine: Engine | None, scope: ToolScope) -> FastMCP:
    """The FastMCP server with the five read-only tools, answering for `scope` only. Each tool
    runs its database work on a worker thread, so a server inside an async app doesn't block.
    With no engine it can list its tools, and every call is refused."""
    tools = ToolServer(engine, scope)
    server = FastMCP(SERVER_NAME, log_level="WARNING")

    async def search_players(
        names: Annotated[list[str], Field(description="Player names, 1 to 10")],
    ) -> str:
        """Find players by name. Returns up to five matches per name, best first, each with the
        id the other tools take, NBA team and positions."""
        return await anyio.to_thread.run_sync(tools.search_players, names)

    async def get_player_cards(
        player_ids: Annotated[list[str], Field(description="Player ids from search_players")],
        league_id: Annotated[str | None, Field(description="Omit when there is one league")] = None,
    ) -> str:
        """Up to 15 players in one league: who holds them, injury status, this week's games
        and expected points a game (in this league's scoring), and their last five games."""
        return await anyio.to_thread.run_sync(tools.get_player_cards, player_ids, league_id)

    async def get_league_context(
        league_id: Annotated[str | None, Field(description="Omit to list the leagues")] = None,
    ) -> str:
        """One league's scoring, roster rules and this week's saved facts: the matchup, my
        players, adds left and the engine's moves. Without a league id and with several leagues,
        lists the leagues and their ids."""
        return await anyio.to_thread.run_sync(tools.get_league_context, league_id)

    async def get_free_agents(
        league_id: Annotated[str | None, Field(description="Omit when there is one league")] = None,
        position: Annotated[Position | None, Field(description="Only this position")] = None,
        limit: Annotated[int, Field(ge=1, le=MAX_FREE_AGENTS)] = 10,
    ) -> str:
        """The best free agents in one league this week, by expected points over the games they
        have left, with injury status. Anyone picked up since the last weekly run is left out."""
        return await anyio.to_thread.run_sync(tools.get_free_agents, league_id, position, limit)

    async def get_call_history(
        league_id: Annotated[str | None, Field(description="Omit when there is one league")] = None,
        call_type: Annotated[str | None, Field(description="Only this kind of call")] = None,
        limit: Annotated[int, Field(ge=1, le=MAX_CALLS)] = 10,
    ) -> str:
        """The calls the app made in one league, newest first: what was said, the moves, the
        engine's expected value and who made it. Read-only: it never logs a call."""
        return await anyio.to_thread.run_sync(tools.get_call_history, league_id, call_type, limit)

    for fn in (
        search_players, get_player_cards, get_league_context, get_free_agents, get_call_history
    ):  # fmt: skip
        server.add_tool(fn, annotations=READ_ONLY, structured_output=False)
    return server
