"""Run from orchestration/ with python3 -m integrations."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import AUTO_DIR, auto_stream, claude_stream, import_log, post_tool_use


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    hook = commands.add_parser("hook")
    hook.add_argument("task", nargs="?", default=os.getenv("CAUCE_TASK_ID"))
    commands.add_parser("claude").add_argument("task")
    log = commands.add_parser("log")
    log.add_argument("file", type=Path)
    log.add_argument("--stdin", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "hook":
            if args.task:
                payload = json.load(sys.stdin)
                if isinstance(payload, dict):
                    post_tool_use(args.task, payload)
        elif args.command == "claude":
            claude_stream(args.task, sys.stdin)
        elif args.stdin:
            auto_stream(args.file.name, sys.stdin)
        else:
            import_log(AUTO_DIR / args.file if args.file.parent == Path(".") else args.file)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"cauce: {exc}", file=sys.stderr)
        return int(args.command != "hook")
    return 0


if __name__ == "__main__":
    sys.exit(main())
