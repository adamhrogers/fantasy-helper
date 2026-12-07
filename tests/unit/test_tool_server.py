"""The tool server's parts that need no database (M4 A7, ADR 0049)."""

import json
from uuid import uuid4

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from typer.testing import CliRunner

from fantasy_helper.cli.main import app
from fantasy_helper.mcp_server.scope import ToolScope
from fantasy_helper.mcp_server.server import (
    MAX_RESULT_CHARS,
    TOOL_NAMES,
    ToolServer,
    _matches,
    capped,
)
from fantasy_helper.storage.repositories.tool_reads import PlayerName


def test_a_result_over_the_cap_loses_its_longest_lists_tail_and_says_so() -> None:
    payload = {"short": [1, 2], "long": [{"n": i, "pad": "x" * 50} for i in range(500)]}
    out = capped(payload)
    assert len(out) <= MAX_RESULT_CHARS
    parsed = json.loads(out)
    assert parsed["truncated"] is True
    assert parsed["short"] == [1, 2]
    assert parsed["long"][0]["n"] == 0  # best or newest first, so the tail goes


def test_a_small_result_is_compact_and_untouched() -> None:
    assert capped({"a": [1], "b": None}) == '{"a":[1],"b":null}'


def test_a_result_that_cant_be_trimmed_is_an_error() -> None:
    with pytest.raises(ToolError):
        capped({"blob": "x" * (MAX_RESULT_CHARS + 1)})


def test_name_matching_ranks_exact_then_word_starts_then_inside() -> None:
    def p(name: str) -> PlayerName:
        return PlayerName(uuid4(), name, None, ())

    names = [p("Jalen Williams"), p("Jaylin Williams"), p("Jalen Brunson"), p("Grant Williams")]
    assert [m.full_name for m in _matches("jalen williams", names)] == ["Jalen Williams"]
    assert [m.full_name for m in _matches("ja will", names)] == [
        "Jalen Williams",
        "Jaylin Williams",
    ]
    assert [m.full_name for m in _matches("illiam", names)] == [
        "Grant Williams", "Jalen Williams", "Jaylin Williams",
    ]  # fmt: skip
    assert _matches("  ", names) == []


def test_without_a_database_every_call_is_refused() -> None:
    tools = ToolServer(None, ToolScope(user_id=uuid4()))
    with pytest.raises(ToolError, match="no database"):
        tools.search_players(["jokic"])


def test_fh_brain_tools_lists_the_tools_without_a_database() -> None:
    result = CliRunner().invoke(app, ["brain", "tools"])
    assert result.exit_code == 0, result.output
    listed = [line for line in result.output.splitlines() if line and not line.startswith(" ")]
    assert tuple(listed) == TOOL_NAMES
