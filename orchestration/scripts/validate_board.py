"""
validate_board.py: check tasks.yaml before letting a fleet loose on it.

Errors (exit 1, fleet.sh refuses to start):
    duplicate ids, a depends_on pointing at a task that does not exist,
    dependency cycles (those tasks could never become eligible), a todo
    task with an empty scope, an unknown status, an unknown agent name.
Warnings (printed, not fatal):
    two not done tasks with overlapping scope and NO dependency path
    between them: they will be serialized at claim time and may conflict
    at merge; add a depends_on edge or split the scope. A done task
    whose dependencies are not done.

Pure check_board() is unit tested; the CLI just prints its result.

    python orchestration/scripts/validate_board.py [--quiet]
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from router import KNOWN_AGENTS, scopes_overlap

VALID_STATUS = {"todo", "claimed", "done"}
VALID_AGENTS = set(KNOWN_AGENTS) | {"human"}


def _ancestors(tid: str, deps: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(deps.get(tid, []))
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(deps.get(cur, []))
    return seen


def find_cycles(deps: dict[str, list[str]]) -> list[list[str]]:
    """Every elementary cycle found by DFS, each reported once."""
    cycles: list[list[str]] = []
    seen_keys: set[frozenset[str]] = set()
    state: dict[str, int] = {}  # 0 new, 1 on stack, 2 done
    stack: list[str] = []

    def visit(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in deps.get(node, []):
            if nxt not in deps:
                continue
            if state.get(nxt, 0) == 0:
                visit(nxt)
            elif state.get(nxt) == 1:
                cyc = stack[stack.index(nxt):] + [nxt]
                key = frozenset(cyc)
                if key not in seen_keys:
                    seen_keys.add(key)
                    cycles.append(cyc)
        stack.pop()
        state[node] = 2

    for node in deps:
        if state.get(node, 0) == 0:
            visit(node)
    return cycles


def check_board(data: dict[str, Any]) -> tuple[list[str], list[str]]:
    tasks = data.get("tasks") or []
    errors: list[str] = []
    warnings: list[str] = []

    ids = [t.get("id") for t in tasks]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        errors.append(f"duplicate task ids: {', '.join(map(str, dupes))}")
    by_id = {t.get("id"): t for t in tasks}
    deps = {t.get("id"): list(t.get("depends_on") or []) for t in tasks}

    for t in tasks:
        tid = t.get("id")
        for d in deps[tid]:
            if d not in by_id:
                errors.append(f"{tid} depends on unknown task {d}")
        status = t.get("status", "todo")
        if status not in VALID_STATUS:
            errors.append(f"{tid} has unknown status {status!r}")
        if status != "done" and not (t.get("scope") or []):
            errors.append(f"{tid} has an empty scope (claim conflict checks cannot protect it)")
        bad_agents = [a for a in t.get("agents") or [] if a not in VALID_AGENTS]
        if bad_agents:
            errors.append(f"{tid} lists unknown agents {bad_agents} (valid: {', '.join(sorted(VALID_AGENTS))})")
        if status == "done":
            undone = [d for d in deps[tid] if (by_id.get(d) or {}).get("status") != "done" and d in by_id]
            if undone:
                warnings.append(f"{tid} is done but its dependencies {undone} are not")

    for cyc in find_cycles(deps):
        errors.append("dependency cycle (never eligible): " + " -> ".join(map(str, cyc)))

    open_tasks = [t for t in tasks if t.get("status") != "done"]
    for i, a in enumerate(open_tasks):
        anc_a = _ancestors(a["id"], deps)
        for b in open_tasks[i + 1:]:
            if b["id"] in anc_a or a["id"] in _ancestors(b["id"], deps):
                continue
            if scopes_overlap(a.get("scope") or [], b.get("scope") or []):
                warnings.append(
                    f"{a['id']} and {b['id']} can run in parallel but share paths: they will be "
                    f"serialized at claim time; add a depends_on edge if one needs the other's result"
                )
    return errors, warnings


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Cauce's task board.")
    parser.add_argument("--quiet", action="store_true", help="only print errors")
    args = parser.parse_args()
    from common import CauceError, load_tasks  # noqa: PLC0415  (keeps check_board import free)
    try:
        data = load_tasks()
    except CauceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
    errors, warnings = check_board(data)
    total = len(data.get("tasks") or [])
    for e in errors:
        print(f"ERROR   {e}")
    if not args.quiet:
        for w in warnings:
            print(f"warning {w}")
    if errors:
        print(f"\nboard has {len(errors)} error(s) across {total} tasks: fix them before starting a fleet")
        sys.exit(1)
    if not args.quiet:
        print(f"board OK: {total} tasks, {len(warnings)} warning(s)")


if __name__ == "__main__":
    main()
