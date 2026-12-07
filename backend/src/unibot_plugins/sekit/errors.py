"""The one error type of the Software Engineering AINAs."""

from __future__ import annotations

from mcp.server.mcpserver.exceptions import ToolError


class SeError(ToolError):
    """A domain error: the MCP result is an error whose text the model reads and can act on."""
