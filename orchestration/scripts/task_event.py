"""
task_event.py: small, safe edits to one task's runtime state.

    python orchestration/scripts/task_event.py escalate T014 ["why"]
        attempts += 1, so the next launch uses one tier stronger model
        (autopilot's [e] option calls this).
    python orchestration/scripts/task_event.py release T014
        give a claimed task back to the board (status todo, owner cleared)
        WITHOUT throwing away its branch or worktree: whoever claims it next
        resumes from the committed work. Use it when an agent got stuck or
        you want another agent to take over.
    python orchestration/scripts/task_event.py note T014 "text"
        append a human note to the task's handoff, passed on to dependents.

All edits go through push_tasks_with_retry (same lock and retry as claim).
"""

from __future__ import annotations

import argparse
from typing import Any

from common import CauceError, assert_main_checkout, fail, find_task, now_iso, push_tasks_with_retry


def record_failure(task_id: str, reason: str) -> dict[str, Any]:
    """attempts += 1 and remember why. Used by finish_task.py (tests failed,
    merge conflict) and by `escalate`."""
    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        t = find_task(data, task_id)
        if t is None:
            raise CauceError(f"no task {task_id!r}")
        t["attempts"] = int(t.get("attempts") or 0) + 1
        t["last_failure"] = f"[{now_iso()}] {reason.strip()}"[-4000:]
        return data
    return push_tasks_with_retry(mutate, commit_message=f"chore(tasks): {task_id} attempt failed")


def release(task_id: str) -> None:
    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        t = find_task(data, task_id)
        if t is None:
            raise CauceError(f"no task {task_id!r}")
        if t.get("status") != "claimed":
            raise CauceError(f"{task_id} is {t.get('status')!r}, only claimed tasks can be released")
        t["released_from"] = t.get("owner")
        t["status"] = "todo"
        t["owner"] = None
        t["claimed_at"] = None
        return data
    push_tasks_with_retry(mutate, commit_message=f"chore(tasks): release {task_id}")


def add_note(task_id: str, text: str) -> None:
    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        t = find_task(data, task_id)
        if t is None:
            raise CauceError(f"no task {task_id!r}")
        h = t.setdefault("handoff", {}) or {}
        t["handoff"] = h
        h["notes"] = ((h.get("notes") or "") + f"\n[human note] {text.strip()}").strip()
        return data
    push_tasks_with_retry(mutate, commit_message=f"chore(tasks): note on {task_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Edit one Cauce task's runtime state.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("escalate")
    e.add_argument("task_id")
    e.add_argument("reason", nargs="?", default="a human asked for another pass with a stronger model")
    r = sub.add_parser("release")
    r.add_argument("task_id")
    n = sub.add_parser("note")
    n.add_argument("task_id")
    n.add_argument("text")
    args = parser.parse_args()
    try:
        assert_main_checkout()
        if args.cmd == "escalate":
            record_failure(args.task_id, args.reason)
            print(f"{args.task_id}: escalated, next launch uses a stronger tier")
        elif args.cmd == "release":
            release(args.task_id)
            print(f"{args.task_id}: back on the board; its branch and worktree are kept for whoever claims it next")
        else:
            add_note(args.task_id, args.text)
            print(f"{args.task_id}: note added")
    except CauceError as exc:
        fail(str(exc))


if __name__ == "__main__":
    main()
