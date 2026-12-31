"""The read-only tools as plain calls, for the chat (ADR 0071): code, not the model, picks what to
look up, so there is no tool call to pay for. Same bodies, same limits, same scope."""

import json
from collections.abc import Mapping
from typing import Any

from mcp.server.fastmcp.exceptions import ToolError

from fantasy_helper.domain.chat import Lookup, LookupRefusedError
from fantasy_helper.mcp_server.server import MoveIn, ToolServer


def lookups(server: ToolServer) -> Lookup:
    def look(tool: str, args: Mapping[str, Any]) -> dict[str, Any]:
        league = args.get("league_id")
        try:
            match tool:
                case "search_players":
                    raw = server.search_players(args["names"])
                case "get_player_cards":
                    raw = server.get_player_cards(args["player_ids"], league)
                case "get_league_context":
                    raw = server.get_league_context(league)
                case "get_free_agents":
                    raw = server.get_free_agents(league, None, args["limit"])
                case "evaluate_move":
                    moves = [MoveIn.model_validate(m) for m in args["moves"]]
                    raw = server.evaluate_move(moves, league)
                case "get_player_outlook":
                    raw = server.get_player_outlook(args["player_ids"], league)
                case "get_rest_of_season":
                    raw = server.get_rest_of_season(league)
                case _:
                    raise ValueError(f"the chat has no lookup {tool!r}")
        except ToolError as exc:
            raise LookupRefusedError(str(exc)) from exc
        found: dict[str, Any] = json.loads(raw)
        return found

    return look
