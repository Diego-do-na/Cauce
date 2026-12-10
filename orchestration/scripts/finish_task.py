"""
finish_task.py — close out a claimed task.

Usage:
    python orchestration/scripts/finish_task.py --task-id T002

Run this from the main repo checkout (not from inside the task's own
worktree) — it needs to update tasks.yaml on main, which every task
branch shares, so that update always happens against main directly
rather than through whatever branch a worktree happens to be on.

Flow:
    1. Look up the task, make sure it's status=claimed and has a branch.
    2. Refuse if the branch has no commits beyond main — nothing to
       finish, and without this check a task can be marked done with
       zero actual work (its "empty" branch merges "cleanly" trivially).
    3. If the task declared its own `test_paths` (not every task needs
       one — a DB-scaffolding task doesn't, a "measure this endpoint's
       latency" task should): run them (CAUCE_TEST_CMD, default "pytest")
       in the task's own worktree. A failure blocks exactly like a merge
       conflict below — nothing pushed, task stays claimed, fix and re-run.
    4. check_merge.py: would `branch` merge cleanly into main?
       - CONFLICT: push nothing, tasks.yaml is left untouched, notify the
         task's owner specifically, exit non-zero.
       - CLEAN: push the work branch, merge it into main FOR REAL and
         push main (merge_branch_to_main — this is what actually gets the
         task's files into the tree everyone/every new worktree branches
         from, not just a status flip), then best-effort clean up the
         now-redundant worktree and branch (cleanup_task_worktree —
         `git worktree remove`, `git branch -d` [never -D: refuses rather
         than forcing past an unmerged branch], `git push origin --delete`;
         any failure here is only a warning, never fatal), then atomically
         flip the task to status=done/done_at=now in tasks.yaml (same
         retry pattern as claim_task.py), notify Discord, and print any
         tasks that just became unblocked (their depends_on are now all
         satisfied) — this script never auto-claims them, it only surfaces
         them.
"""

from __future__ import annotations

import argparse
import os
from typing import Any

from check_merge import check_merge_conflict
from common import (
    CauceError,
    _default_base_branch,
    assert_main_checkout,
    branch_has_real_work,
    cleanup_task_worktree,
    dependencies_satisfied,
    fail,
    find_task,
    load_tasks,
    local_repo_lock,
    merge_branch_to_main,
    now_iso,
    push_tasks_with_retry,
    run_declared_tests,
    run_git,
    sync_board,
    task_worktree_path,
    tasks_by_id,
)
from notify_discord import notify
from prompt import HANDOFF_FILE
from task_event import record_failure


def collect_handoff(task_id: str, branch: str) -> dict[str, Any]:
    """What the next agent should know about this task, captured BEFORE the
    worktree is cleaned up: files changed vs the base branch, commit
    subjects, and the agent's own .cauce-handoff.md if it wrote one.
    Best effort: any git hiccup just means a thinner handoff."""
    handoff: dict[str, Any] = {"files": [], "commits": [], "notes": ""}
    try:
        base = _default_base_branch()
        ref = f"origin/{base}"
        if run_git(["rev-parse", "--verify", "--quiet", ref], check=False).returncode != 0:
            ref = base
        files = run_git(["diff", "--name-only", f"{ref}...{branch}"], check=False).stdout.split()
        commits = run_git(["log", "--format=%s", "--no-merges", f"{ref}..{branch}"], check=False).stdout
        handoff["files"] = files[:60]
        handoff["commits"] = [c for c in commits.splitlines() if c.strip()][:12]
    except CauceError:
        pass
    note_path = task_worktree_path(task_id) / HANDOFF_FILE
    try:
        if note_path.exists():
            handoff["notes"] = note_path.read_text(encoding="utf-8", errors="replace").strip()[:4000]
    except OSError:
        pass
    return handoff


def distill_card(task: dict[str, Any], handoff: dict[str, Any]) -> str:
    """Optional (local.yaml distill: true + a helper agent): turn the raw
    handoff into a short interface card that dependents read instead of the
    full notes. Any failure just means no card."""
    try:
        from local_config import load_local  # noqa: PLC0415
        if not load_local().get("distill"):
            return ""
        from context_pack import signatures  # noqa: PLC0415
        from headless import run_headless  # noqa: PLC0415
        wt = task_worktree_path(task["id"])
        sigs = []
        for f in (handoff.get("files") or [])[:12]:
            found = signatures(wt / f)
            if found:
                sigs.append(f + "\n    " + "\n    ".join(found))
        prompt = (
            "Write an INTERFACE CARD for the next coding agents that will build on this finished task. "
            "At most 12 lines, no preamble: what it provides, the exact functions/endpoints/files to use "
            "(with signatures), how to call them, and cautions. Only facts from the material below.\n\n"
            f"TASK {task['id']}: {task.get('title', '')}\n{task.get('description', '')}\n\n"
            f"COMMITS: {'; '.join(handoff.get('commits') or [])}\n"
            f"SIGNATURES:\n{chr(10).join(sigs) or 'n/a'}\n\nAGENT NOTES:\n{handoff.get('notes') or 'none'}"
        )
        return (run_headless(prompt) or "")[:2000]
    except Exception:  # noqa: BLE001
        return ""


def _minutes_since(iso: str | None) -> float | None:
    from datetime import datetime, timezone
    try:
        start = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return round((datetime.now(timezone.utc) - start).total_seconds() / 60, 1)


def _newly_unblocked(data: dict[str, Any], just_finished_id: str) -> list[dict[str, Any]]:
    by_id = tasks_by_id(data)
    unblocked = []
    for task in data.get("tasks", []):
        if task.get("status") != "todo":
            continue
        if just_finished_id not in (task.get("depends_on") or []):
            continue
        if dependencies_satisfied(task, by_id):
            unblocked.append(task)
    return unblocked


def main() -> None:
    parser = argparse.ArgumentParser(description="Finish a claimed Cauce task.")
    parser.add_argument("--task-id", required=True)
    args = parser.parse_args()
    task_id = args.task_id

    try:
        assert_main_checkout()
        # Under the same local lock push_tasks_with_retry uses below: this
        # read needs to be fresh (we're about to look up the task's branch
        # and test-merge it), and an unlocked pull here could otherwise
        # race against another local process's own locked critical section.
        with local_repo_lock():
            sync_board()
            data = load_tasks()
        task = find_task(data, task_id)
        if task is None:
            fail(f"no task with id {task_id!r} in tasks.yaml")
            return
        if task.get("status") != "claimed":
            fail(f"task {task_id} is status={task.get('status')!r}, expected 'claimed'")
            return
        branch = task.get("branch")
        if not branch:
            fail(f"task {task_id} has no branch recorded")
            return

        if not branch_has_real_work(branch):
            fail(
                f"{branch} has no commits beyond main — nothing to finish. "
                f"Did the agent actually do the work and commit it? "
                f"(cd into the task's worktree, check `git log`/`git status`, "
                f"commit the real work, then re-run finish_task.py)"
            )
            return

        # Mechanical scope check: files the branch changed outside the task's
        # declared scope. Warn by default; CAUCE_SCOPE_STRICT=1 refuses.
        from session import git_facts, outside_scope  # noqa: PLC0415
        out_of_scope = outside_scope(git_facts(task)["files"], task.get("scope") or [])
        if out_of_scope:
            print(f"WARNING: {task_id} changed files outside its scope: {', '.join(out_of_scope[:15])}")
            if os.environ.get("CAUCE_SCOPE_STRICT") == "1":
                fail("CAUCE_SCOPE_STRICT=1: move those changes to their own task, or unset it to allow")
                return

        test_result = None
        if task.get("test_paths"):
            worktree = task_worktree_path(task_id)
            if not worktree.exists():
                fail(
                    f"task {task_id} declared test_paths {task['test_paths']!r} but its "
                    f"worktree ({worktree}) doesn't exist — can't run them. If it was "
                    f"already cleaned up, something is inconsistent; investigate by hand."
                )
                return
            print(f"Running {task_id}'s declared tests in {worktree}...")
            test_result = run_declared_tests(task, worktree)
    except CauceError as exc:
        fail(str(exc))
        return

    owner = task.get("owner") or "unknown"

    if test_result is not None and test_result.returncode != 0:
        print(f"TESTS FAILED for {task_id} ({', '.join(task['test_paths'])}):")
        print(test_result.stdout[-4000:])
        print(test_result.stderr[-4000:])
        print("Nothing was pushed and the task was NOT marked done.")
        try:
            record_failure(task_id, "declared tests failed:\n" + (test_result.stdout[-1500:] + "\n" + test_result.stderr[-500:]).strip())
            print("(recorded as a failed attempt: the next launch gets the failure output and a stronger tier)")
        except CauceError as exc:
            print(f"(could not record the failed attempt: {exc})")
        print(f"Fix the failure in {task_worktree_path(task_id)}, commit, then re-run:")
        print(f"    python orchestration/scripts/finish_task.py --task-id {task_id}")
        notify("tests_failed", task, owner)
        raise SystemExit(1)

    try:
        print(f"Checking whether {branch} merges cleanly into main...")
        conflict = check_merge_conflict(branch)
    except CauceError as exc:
        fail(str(exc))
        return

    if conflict:
        print(f"CONFLICT: {branch} does not merge cleanly into main.")
        print("Nothing was pushed and the task was NOT marked done.")
        try:
            record_failure(task_id, f"{branch} did not merge cleanly into main (conflict); rebase onto main first")
        except CauceError as exc:
            print(f"(could not record the failed attempt: {exc})")
        print(f"Resolve the conflict manually (rebase/merge {branch} onto main), then re-run:")
        print(f"    python orchestration/scripts/finish_task.py --task-id {task_id}")
        notify("conflict", task, owner)
        raise SystemExit(1)

    try:
        # Push the work branch itself first. It already exists as a ref in
        # this repo (worktrees share the object store), so this works even
        # if finish_task.py is run from the main checkout, not the worktree.
        push_branch = run_git(["push", "origin", f"{branch}:{branch}"], check=False)
        if push_branch.returncode != 0:
            raise CauceError(f"could not push {branch}: {push_branch.stderr.strip()}")

        # Capture the handoff now: cleanup below deletes the worktree that
        # holds the agent's .cauce-handoff.md.
        handoff = collect_handoff(task_id, branch)
        if out_of_scope:
            handoff["out_of_scope"] = out_of_scope[:30]
        tokens = None
        try:
            from session import claude_usage  # noqa: PLC0415
            tokens = claude_usage(task)
        except Exception:  # noqa: BLE001 - telemetry must never block a finish
            tokens = None
        card = distill_card(task, handoff)
        if card:
            handoff["card"] = card

        # This is what actually lands the task's files in main -- without
        # it, every finished task stays stranded on its own branch forever
        # and no one (least of all the next agent claiming a dependent
        # task) ever sees the result outside that one branch.
        print(f"Merging {branch} into main...")
        merge_branch_to_main(branch, commit_message=f"merge: {task_id} ({task['title']}) into main")

        # Best-effort: the branch is already safely in main at this point,
        # so its own worktree/branch are no longer needed. Any failure here
        # is only a warning (printed by cleanup_task_worktree itself) --
        # this must never stop the task from being marked done below.
        print(f"Cleaning up {branch}'s worktree...")
        cleanup_task_worktree(task_id, branch)

        def mutate(data: dict[str, Any]) -> dict[str, Any]:
            current = find_task(data, task_id)
            if current is None:
                raise CauceError(f"task {task_id} disappeared from tasks.yaml during finish")
            current["status"] = "done"
            current["done_at"] = now_iso()
            human = [ln for ln in str((current.get("handoff") or {}).get("notes") or "").splitlines()
                     if ln.startswith("[human note]")]
            if human:  # notes added with `cauce note` / the dashboard survive the finish
                handoff["notes"] = "\n".join([handoff.get("notes") or "", *human]).strip()
            current["handoff"] = handoff
            current.pop("checkpoint", None)
            if tokens:
                current["tokens"] = tokens
            from memory import add_entry, extract_lessons  # noqa: PLC0415
            from router import task_kind  # noqa: PLC0415
            for lesson in extract_lessons(handoff.get("notes") or ""):
                add_entry(data, lesson, list(current.get("scope") or []), [task_kind(current)],
                          source=task_id, at=now_iso())
            minutes = _minutes_since(current.get("claimed_at"))
            if minutes is not None:
                current["duration_min"] = minutes
            return data

        data = push_tasks_with_retry(mutate, commit_message=f"chore(tasks): {task_id} done")
    except CauceError as exc:
        fail(str(exc))
        return

    print(f"Done: {task_id} ({task['title']}) pushed and marked done.")
    print(f"  handoff: {len(handoff['files'])} files, {len(handoff['commits'])} commits"
          f"{', agent notes captured' if handoff['notes'] else ', no agent notes (' + HANDOFF_FILE + ' missing)'}"
          f"{', interface card' if handoff.get('card') else ''}")
    lessons = [m for m in (data.get("memory") or []) if m.get("source") == task_id]
    if lessons:
        print(f"  memory:  {len(lessons)} lesson(s) added to the project memory")
    notify("done", task, owner)

    unblocked = _newly_unblocked(data, task_id)
    if unblocked:
        print("\nNewly unblocked tasks (not auto-claimed):")
        for t in unblocked:
            print(f"  - {t['id']}: {t['title']}")


if __name__ == "__main__":
    main()
