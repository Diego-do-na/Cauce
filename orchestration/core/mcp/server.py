"""Build and run the Cauce MCP server (FastMCP over stdio).

    cd orchestration && python -m core.mcp            # what MCP clients launch

The server only wires registered tools into FastMCP; the tools themselves live
in ``core/mcp/tools/`` (see registry.py). ``mcp`` is imported lazily so the rest
of core (and the tool functions) work without it.
"""

from __future__ import annotations

import sys
from typing import Any

from .registry import list_tools

NAME = "cauce"
INSTRUCTIONS = (
    "Cauce coordinates several coding agents on one repo. Protocol: call next_task "
    "once (pass agent=<your CLI name>), work only inside task.scope in claim.worktree "
    "on claim.branch, commit, then call finish with a contract v1 result. report, "
    "events, board and remember are optional. Never push and never edit "
    "orchestration/tasks.yaml: Cauce does both for you."
)


def build_server(name: str = NAME) -> Any:
    from mcp.server.fastmcp import FastMCP  # noqa: PLC0415

    server = FastMCP(name, instructions=INSTRUCTIONS)
    for t in list_tools():
        server.add_tool(t.fn, name=t.name, description=t.description)
    return server


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--list" in argv:  # quick check without an MCP client
        for t in list_tools():
            print(f"{t.name}: {t.description.splitlines()[0]}")
        return 0
    try:
        server = build_server()
    except ImportError:
        print("error: the `mcp` package is missing: pip install -r orchestration/requirements.txt",
              file=sys.stderr)
        return 1
    server.run(transport="stdio")
    return 0
