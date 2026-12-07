"""Deterministic in-process MCP servers that replay a recorded ``tools/list`` for packages whose server is not Python.

``examples/excalidraw-aina`` serves the upstream Excalidraw MCP server through a Node bridge. Its tool table is
recorded in ``fixtures/excalidraw_tools.json`` (all 26 upstream tools, verbatim; the package exposes 25), so the
package registers through the real ``POST /ainas/packages`` route with the tool digests a live server would give.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import mcp_types as types
from mcp.server.lowlevel import Server

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def recorded_tools(name: str) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((FIXTURES / f"{name}_tools.json").read_text("utf-8")))


def replay_server(name: str) -> Server[Any]:
    """A lowlevel MCP server listing the recorded tools; every call returns a fixed text result."""
    recorded = recorded_tools(name)
    return static_server(recorded["server"]["name"], recorded["server"]["version"], recorded["tools"])


def static_server(name: str, version: str, tools: list[dict[str, Any]]) -> Server[Any]:
    """A lowlevel MCP server listing ``tools`` (``name``, ``description``, ``inputSchema``); every call returns a
    fixed text result."""
    listed = [
        types.Tool(name=item["name"], description=item.get("description"), input_schema=item["inputSchema"])
        for item in tools
    ]
    known = {tool.name for tool in listed}

    async def list_tools(_context: Any, _params: types.PaginatedRequestParams | None) -> types.ListToolsResult:
        return types.ListToolsResult(tools=listed)

    async def call_tool(_context: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        if params.name not in known:
            return types.CallToolResult(content=[types.TextContent(type="text", text="Unknown tool")], is_error=True)
        return types.CallToolResult(content=[types.TextContent(type="text", text=f"replayed {params.name}")])

    return Server(name, version=version, on_list_tools=list_tools, on_call_tool=call_tool)
