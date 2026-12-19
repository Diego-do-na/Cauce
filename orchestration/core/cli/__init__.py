"""Agent CLI. Run from orchestration/ with python -m core.cli."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from core.contract import ContractError, assert_valid


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parse_args(argv):
    parser = Parser(prog="python -m core.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    next_task = commands.add_parser("next", help="claim or resume a task")
    next_task.add_argument("--owner")
    next_task.add_argument("--agent")
    next_task.add_argument("--task-id", help="resume this claimed task")
    finish = commands.add_parser("finish", help="submit a contract v1 result")
    finish.add_argument("--input", default="-", help="JSON file, or - for stdin (default)")
    board = commands.add_parser("board", help="show the current board")
    board.add_argument("--status", choices=("todo", "claimed", "done"))
    for cmd in (next_task, finish, board):
        cmd.add_argument("--json", action="store_true", help="emit compact JSON")
    return parser.parse_args(argv)


def read_result(source):
    raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    result = json.loads(raw)
    # Python accepts NaN, Infinity and overflowing exponents even in JSON.
    json.dumps(result, allow_nan=False)
    assert_valid(result, "finish")
    return result


def tool(name):
    """Call plain Python tools, without starting a server or importing FastMCP."""
    try:
        from core.mcp.registry import get
        import core.mcp.tools  # Load the package before registry discovery (namesake function).
    except ModuleNotFoundError as exc:
        if exc.name != "core.mcp":
            raise
        from . import standalone
        return getattr(standalone, name)
    return get(name).fn


def dispatch(args):
    if args.command == "finish":
        result = read_result(args.input)
        return tool("finish")(result)
    if args.command == "board":
        return tool("board")(status=args.status)
    import core.payload.sections  # Likewise, sections is also an exported function.
    return tool("next_task")(owner=args.owner, agent=args.agent, task_id=args.task_id)


def main(argv=None):
    code = 0
    try:
        args = parse_args(argv)
        with redirect_stdout(sys.stderr):
            result = dispatch(args)
        if result.get("ok") is False:
            code = 1
        output = json.dumps(result, ensure_ascii=False, allow_nan=False,
                            **({"separators": (",", ":")} if args.json else {"indent": 2}))
    except Exception as exc:
        code = 2 if isinstance(exc, ValueError) else 1
        error = {"error": str(exc)}
        if isinstance(exc, ContractError):
            error["errors"] = exc.errors
        output = json.dumps(error, ensure_ascii=False)
    print(output)
    return code
