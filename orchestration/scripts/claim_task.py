"""
claim_task.py — pick the next eligible task, claim it, and set you up a
worktree to do the work in.

Usage:
    python orchestration/scripts/claim_task.py [--owner "Name"]

Algorithm:
    1. git pull.
    2. Among tasks with status=todo whose depends_on are all done, that
       this owner's agent may take (the optional `agents` list) and whose
       `scope` doesn't overlap any task currently status=claimed, take the
       one router.py ranks highest for this agent (critical path first,
       then agent strengths, cost fit and history; CAUCE_ROUTER=fifo means
       plain file order). If every candidate is blocked, abort with a
       clear error listing why.
    3. Set owner/agent/status/claimed_at/route and push. If the push is
       rejected because someone else claimed first, pull --rebase and
       restart the whole search from scratch (up to 5 attempts).
    4. On success, create a worktree at ../task-<id> on a new branch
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
from prompt import HANDOFF_FILE


# Agent identity and allow-lists live in router.py now (one definition,
# shared with the dashboard); re-exported here for older imports.
from router import agent_allowed, agent_of, rank_candidates, router_mode  # noqa: E402,F401


def _eligible_tasks(data: dict[str, Any]) -> list[dict[str, Any]]:
    by_id = tasks_by_id(data)
    return [
        task
        for task in data.get("tasks", [])
        if task.get("status") == "todo" and dependencies_satisfied(task, by_id)
    ]


def _touched_files(data: dict[str, Any]) -> dict[str, list[str]]:
    """Conflict prediction: for every claimed task with a worktree on this
    machine, the files it has REALLY changed so far (committed or not), so
    the router does not hand out a task that would collide with work that
    strayed outside its declared scope. Best effort, never blocks a claim."""
    out: dict[str, list[str]] = {}
    try:
        from session import git_facts  # noqa: PLC0415
        for t in data.get("tasks", []):
            if t.get("status") == "claimed" and task_worktree_path(t["id"]).is_dir():
                f = git_facts(t)
                out[t["id"]] = sorted(set(f["files"]) | set(f["uncommitted"]))
    except Exception:  # noqa: BLE001
        return {}
    return out


def pick_task(data: dict[str, Any], owner: str) -> dict[str, Any]:
    """The task this owner's agent should take next, chosen by router.py
    (critical path, agent strengths, cost fit, history; see its docstring).
    Hard rules are unchanged: only todo tasks with every dependency done,
    allowed for this agent, whose scope does not overlap a claimed task.
    CAUCE_ROUTER=fifo restores plain file order. Raises CauceError when
    nothing fits."""
    if not _eligible_tasks(data):
        raise CauceError("no eligible task: nothing is status=todo with all dependencies done")
    ranked, blocked = rank_candidates(data, owner, touched=_touched_files(data))
    if not ranked:
        raise CauceError(
            f"no eligible task for {owner!r}: every candidate is blocked: " + "; ".join(blocked)
        )
    best = ranked[0]
    task = best["task"]
    task["_route"] = {
        "mode": router_mode(),
        "score": best["score"],
        "reasons": best["reasons"],
        "tier": best["tier"],
        "kind": best["kind"],
        "alternatives": [e["task"]["id"] for e in ranked[1:4]],
    }
    return task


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
        candidate["agent"] = agent_of(owner) or "human"
        route = candidate.pop("_route", None) or {}
        candidate["route"] = {k: route[k] for k in ("mode", "score", "tier", "kind", "reasons") if k in route}
        claimed_holder["task"] = dict(candidate)
        claimed_holder["task"]["_alternatives"] = route.get("alternatives", [])
        return data

    push_tasks_with_retry(mutate, commit_message=f"chore(tasks): {owner} claims a task", max_attempts=max_attempts)
    return claimed_holder["task"]


def _ensure_handoff_ignored() -> None:
    """Agents write .cauce-handoff.md in their worktree root (prompt.py asks
    them to). List it in the repo's shared info/exclude so it can never be
    committed by accident; this touches no tracked file."""
    common_dir = run_git(["rev-parse", "--git-common-dir"], check=False).stdout.strip()
    if not common_dir:
        return
    exclude = Path(common_dir)
    if not exclude.is_absolute():
        exclude = REPO_ROOT / exclude
    exclude = exclude / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        current = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if HANDOFF_FILE not in current.split():
            with open(exclude, "a", encoding="utf-8") as f:
                f.write(("" if current.endswith("\n") or not current else "\n") + HANDOFF_FILE + "\n")
    except OSError:
        pass  # cosmetic safety net only; never block a claim on it


def create_worktree(task_id: str) -> Path:
    """New worktree on task/<id> from the base branch. If the task was
    released earlier (task_event.py release), its worktree and/or branch
    may still exist: reuse them so the next agent resumes the committed
    work instead of failing or starting over."""
    _ensure_handoff_ignored()
    branch = f"task/{task_id}"
    worktree_path = task_worktree_path(task_id)
    if worktree_path.exists():
        head = run_git(["-C", str(worktree_path), "rev-parse", "--abbrev-ref", "HEAD"], check=False)
        if head.returncode == 0 and head.stdout.strip() == branch:
            print(f"(resuming existing worktree {worktree_path} on {branch})")
            return worktree_path
        raise CauceError(f"worktree path already exists and is not on {branch}: {worktree_path}")
    branch_exists = run_git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], check=False).returncode == 0
    if branch_exists:
        run_git(["worktree", "add", str(worktree_path), branch])
        print(f"(resuming existing branch {branch} in a fresh worktree)")
        return worktree_path
    args = ["worktree", "add", "--no-track", str(worktree_path), "-b", branch]
    if EXTERNAL:
        # The user's own checkout may be sitting on any branch (and its local
        # main may be behind): start from the freshest origin/<base>, so the
        # task sees every dependency teammates already merged.
        base = _default_base_branch()
        run_git(["fetch", "--quiet", "origin", base], check=False)
        fresh = run_git(["rev-parse", "--verify", "--quiet", f"origin/{base}"], check=False).returncode == 0
        args.append(f"origin/{base}" if fresh else base)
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
    print(f"  suggested_model: {task.get('suggested_model') or ''}")
    route = task.get("route") or {}
    if route:
        print(f"  route:           {route.get('kind')}, {route.get('tier')} tier, score {route.get('score')}"
              f" ({route.get('mode')})")
        if route.get("reasons"):
            print(f"  why:             {'; '.join(route['reasons'])}")
        if task.get("_alternatives"):
            print(f"  next best:       {', '.join(task['_alternatives'])}")
    print(f"  worktree:        {worktree_path}")

    notify("claimed", task, owner)


if __name__ == "__main__":
    main()
