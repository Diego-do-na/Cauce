"""Adapter for installations without core.mcp. All writes use existing scripts."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from core.payload import build_task_payload, invalidate_cache
from core.payload.registry import script
from core.store import Store, main_checkout


def _run(name, *args):
    root = main_checkout()
    path = root / "orchestration" / "scripts" / f"{name}.py"
    proc = subprocess.run([sys.executable, str(path), *args], cwd=root,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return proc.returncode, (proc.stdout + "\n" + proc.stderr).strip()[-4000:]


def board(status=None):
    fields = ("id", "title", "status", "owner", "depends_on", "scope")
    with Store.open() as store:
        return {"counts": store.status_counts(),
                "eligible": [t["id"] for t in store.eligible_tasks()],
                "tasks": [{k: t.get(k) for k in fields} for t in store.list_tasks(status)]}


def next_task(owner=None, agent=None, task_id=None):
    claims = script("claim_task")
    with Store.open() as store:
        if task_id:
            task = store.get_task(task_id)
            if not task or task.get("status") != "claimed":
                raise ValueError(f"no claimed task {task_id!r}")
        else:
            who = owner or os.getenv("CAUCE_OWNER") or claims.get_git_user_name()
            if agent and not owner and not who.endswith(f"-{agent}"):
                who += f"-{agent}"

            def current():
                return max((t for t in store.list_tasks("claimed") if t.get("owner") == who),
                           key=lambda t: str(t.get("claimed_at") or ""), default=None)

            task = current()
            if not task:
                code, output = _run("claim_task", "--owner", who)
                store.ensure_fresh()
                task = current()
                if code or not task:
                    return {"task": None, "owner": who, "reason": output or "claim failed"}
        claim = {"worktree": claims.task_worktree_path(task["id"]), "agent": task.get("agent") or agent}
        return build_task_payload(task, store=store, claim=claim)


def finish(result):
    tid, status = result["task_id"], result["status"]
    with Store.open() as store:
        task = store.get_task(tid)
        if not task or task.get("status") != "claimed":
            return {"ok": False, "task_id": tid, "errors": [f"no claimed task {tid!r}"]}
        note = f"{status}: {result['summary']}"
        if status == "done":
            worktree = script("claim_task").task_worktree_path(tid)
            if worktree.is_dir():
                handoff = worktree / ".cauce-handoff.md"
                if handoff.is_symlink():
                    raise ValueError("refusing to append to a symlink")
                existing = handoff.read_text(encoding="utf-8") if handoff.exists() else ""
                with handoff.open("a", encoding="utf-8") as out:
                    if result["summary"] not in existing:
                        print("\n" + result["summary"], file=out)
                    lessons = [s for s in result["lessons"] if s not in existing]
                    if lessons:
                        print("\n## Lessons", *lessons, sep="\n- ", file=out)
            steps = [("finish_task", "--task-id", tid)]
        elif status == "failed":
            steps = [("task_event", "escalate", tid, note)]
        else:
            if status == "needs_split":
                note += "\n" + json.dumps(result["subtasks_proposed"], ensure_ascii=False)
            steps = [("task_event", "note", tid, note)]
            if status == "blocked":
                steps.append(("task_event", "release", tid))
        outputs = []
        for step in steps:
            code, output = _run(*step)
            outputs.append(output)
            if code:
                break
        invalidate_cache(store, tid)
        return {"ok": not code, "task_id": tid, "status": status,
                "board_status": (store.get_task(tid) or {}).get("status"),
                "output": "\n".join(outputs)}
