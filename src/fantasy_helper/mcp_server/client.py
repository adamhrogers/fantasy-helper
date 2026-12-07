"""The tool server's tools as LangChain tools, in-process (ADR 0049).

`cli` or `api` opens this around a conversation and passes the tools to the brain. The brain never
imports `mcp_server`, so it only ever sees what it is handed. Nothing leaves the process: the MCP
client and server talk over in-memory streams.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session


@asynccontextmanager
async def connected_tools(server: FastMCP) -> AsyncIterator[list[BaseTool]]:
    """The server's tools, usable while the block is open. A tool error (a league outside the
    scope, too many ids) comes back as the tool's text, for the model to read, not as a raise."""
    async with create_connected_server_and_client_session(server) as session:
        yield await load_mcp_tools(session, server_name=server.name)
