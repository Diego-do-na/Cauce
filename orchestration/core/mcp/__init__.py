"""Cauce MCP server: the agent-facing door to the board.

    cd orchestration && python -m core.mcp     # FastMCP over stdio

Tools (one registry, one file per group under ``tools/``): next_task, finish
(required), report, events, board, remember (optional). Add a tool by writing
``core/mcp/tools/<name>.py`` with ``@tool(...)``; never edit server.py. Client
configuration: README.md next to this file.
"""

from .registry import Tool, get, list_tools, load_tools, tool, unregister

__all__ = ["Tool", "tool", "list_tools", "get", "load_tools", "unregister"]
