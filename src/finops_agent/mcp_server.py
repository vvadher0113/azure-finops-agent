"""MCP server: the same read-only tools for Claude Code, GitHub Copilot, or any MCP client.

Run:  finops mcp --data data/demo
Register in Claude Code:  claude mcp add finops -- finops mcp --data /path/to/data

Install the extra first:  pip install -e ".[agent]"
"""

from __future__ import annotations

from .store import CostStore
from .tools import TOOL_SPECS, FinOpsTools


def _server_class():
    """mcp 2.x renamed FastMCP to MCPServer; support both."""
    try:
        from mcp.server.mcpserver import MCPServer

        return MCPServer
    except ImportError:
        from mcp.server.fastmcp import FastMCP

        return FastMCP


def build_server(data_dir: str):
    from mcp.types import ToolAnnotations

    tools = FinOpsTools(CostStore(data_dir))
    server = _server_class()("finops-agent")
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    for spec in TOOL_SPECS:
        server.add_tool(getattr(tools, spec.method), name=spec.name, description=spec.description,
                        annotations=read_only)
    return server


def serve(data_dir: str) -> None:
    build_server(data_dir).run()
