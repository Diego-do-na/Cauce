"""
claim_task.py — pick the next eligible task, claim it, and set you up a
worktree to do the work in.

Usage:
    python orchestration/scripts/claim_task.py [--owner "Name"]

Algorithm:
    1. git pull.
    2. Among tasks with status=todo whose depends_on are all done, take
       the first one (file order) that this owner's agent may take (the
       optional `agents` list) and whose `scope` doesn't overlap any task
       currently status=claimed. Blocked candidates are skipped; if every
       candidate is blocked, abort with a clear error listing why.
    4. Set owner/status/claimed_at and push. If the push is rejected
       because someone else claimed first, pull --rebase and restart the
       whole search from scratch (up to 5 attempts) — the "first eligible
       task" may have changed.
    5. On success, create a worktree at ../task-<id> on a new branch
       task/<id>, print the task details, and notify Discord.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from common import (
    CauceError,
    EXTERNAL,
    REPO_ROOT,
    _default_base_branch,
    assert_main_checkout,
    dependencies_satisfied,
    fail,
    find_scope_conflict,
    get_git_user_name,
    now_iso,
    push_tasks_with_retry,
    run_git,
    task_worktree_path,
    tasks_by_id,
)
from notify_discord import notify


KNOWN_AGENTS = ("cursor-agent", "copilot", "claude", "cursor", "muse", "agy")


def agent_of(owner: str) -> str | None:
    """The agent a loop runs, from its owner name (`<owner>-<agent>`, as fleet.sh and
    autopilot.sh name them). None for a plain human owner."""
    for name in KNOWN_AGENTS:  # longest names first, so "cursor-agent" wins over "cursor"
        if owner.endswith("-" + name):
            return "cursor-agent" if name == "cursor" else name
    return None


def agent_allowed(task: dict[str, Any], owner: str) -> bool:
    """A task may list the agents allowed to take it (`agents`). Empty = anyone.
    "human" in the list means a plain human owner (no agent suffix) may take it."""
    allowed = task.get("agents") or []
    if not allowed:
        return True
    agent = agent_of(owner)
    return (agent or "human") in allowed


def _eligible_tasks(data: dict[str, Any]) -> list[dict[str, Any]]:
    by_id = tasks_by_id(data)
    return [
        task
        for task in data.get("tasks", [])
        if task.get("status") == "todo" and dependencies_satisfied(task, by_id)
    ]


def _find_eligible_task(data: dict[str, Any]) -> dict[str, Any] | None:
    eligible = _eligible_tasks(data)
    return eligible[0] if eligible else None


def pick_task(data: dict[str, Any], owner: str) -> dict[str, Any]:
    """First eligible task (file order) this owner's agent may take and whose scope does
    not overlap any claimed task. Conflicting candidates are skipped, not fatal: with many
    small tasks, one busy file must not stall every loop. Raises CauceError when nothing fits."""
    eligible = _eligible_tasks(data)
    if not eligible:
        raise CauceError("no eligible task: nothing is status=todo with all dependencies done")
    claimed = [t for t in data.get("tasks", []) if t.get("status") == "claimed"]
    blocked: list[str] = []
    for candidate in eligible:
        if not agent_allowed(candidate, owner):
            blocked.append(f"{candidate['id']} (agents: {candidate.get('agents')})")
            continue
        conflict = find_scope_conflict(candidate.get("scope") or [], claimed)
        if conflict is not None:
            blocked.append(f"{candidate['id']} (scope overlaps claimed {conflict['id']})")
            continue
        return candidate
    raise CauceError(
        f"no eligible task for {owner!r}: every candidate is blocked: " + "; ".join(blocked)
    )


def claim_next_task(owner: str, max_attempts: int = 5) -> dict[str, Any]:
    """Runs the full claim flow and returns the claimed task dict (as it
    ended up committed). Raises CauceError on any unrecoverable failure,
    including "nothing to claim" and "scope conflict"."""
    claimed_holder: dict[str, Any] = {}

    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        candidate = pick_task(data, owner)

        candidate["owner"] = owner
        candidate["status"] = "claimed"
        candidate["branch"] = f"task/{candidate['id']}"
        candidate["claimed_at"] = now_iso()
        claimed_holder["task"] = dict(candidate)
        return data

    push_tasks_with_retry(mutate, commit_message=f"chore(tasks): {owner} claims a task", max_attempts=max_attempts)
    return claimed_holder["task"]


def create_worktree(task_id: str) -> Path:
    branch = f"task/{task_id}"
    worktree_path = task_worktree_path(task_id)
    if worktree_path.exists():
        raise CauceError(f"worktree path already exists: {worktree_path}")
    args = ["worktree", "add", str(worktree_path), "-b", branch]
    if EXTERNAL:
        # The user's own checkout may be sitting on any branch: always start
        # the task from the base branch (main), not from whatever HEAD is.
        args.append(_default_base_branch())
    run_git(args)
    return worktree_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Claim the next eligible Cauce task.")
    parser.add_argument("--owner", default=None, help="Defaults to `git config user.name`.")
    args = parser.parse_args()

    owner = args.owner or get_git_user_name()

    try:
        assert_main_checkout()
        # No standalone pull here on purpose: claim_next_task() ->
        # push_tasks_with_retry() already pulls fresh under
        # local_repo_lock() before deciding what's eligible. An extra
        # unlocked pull here would race against another local process's
        # locked critical section instead of just waiting for it.
        task = claim_next_task(owner)
        worktree_path = create_worktree(task["id"])
    except CauceError as exc:
        fail(str(exc))
        return

    print(f"Claimed {task['id']}: {task['title']}")
    print(f"  description:     {task['description']}")
    print(f"  scope:           {task['scope']}")
    print(f"  suggested_model: {task['suggested_model']}")
    print(f"  worktree:        {worktree_path}")

    notify("claimed", task, owner)


if __name__ == "__main__":
    main()
