"""finish: close a task with a contract v1 finish result.

What each status does (all through the existing scripts):

- ``done``: the summary and lessons are written to the worktree's
  ``.cauce-handoff.md`` (appended if the agent already wrote one), then
  ``finish_task.py`` runs: declared tests, merge check, merge into main, board
  flip to done, lessons into project memory. If it refuses, the task stays
  claimed and the output says why; fix, commit and call finish again.
- ``failed``: ``task_event.py escalate`` (attempts += 1, next launch gets a
  stronger tier). The task stays claimed.
- ``blocked``: a note with the summary, then ``task_event.py release``: back
  on the board, branch and worktree kept for whoever claims it next.
- ``needs_split``: a note listing the proposed subtasks. Cauce (a human or
  the orchestrator) decides whether to create them; the task stays claimed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ... import events
from ...contract import validate_finish
from ...payload import invalidate_cache
from .. import backend
from ..backend import output_of
from ..registry import tool

HANDOFF_FILE = ".cauce-handoff.md"


def handoff_text(result: dict[str, Any], existing: str = "") -> str:
    """The handoff finish_task.py captures: the agent's own file (if any) plus
    the result's summary and any lessons not already in it."""
    parts = [existing.rstrip()] if existing.strip() else [f"# {result['task_id']}\n\n{result['summary'].strip()}"]
    if existing.strip() and result["summary"].strip() not in existing:
        parts.append("## Summary (finish)\n\n" + result["summary"].strip())
    files = [f for f in result.get("files_changed") or [] if f not in existing]
    if files and not existing.strip():
        parts.append("## Files\n\n" + "\n".join(f"- {f}" for f in files))
    lessons = [ln.strip() for ln in result.get("lessons") or [] if ln.strip() and ln.strip() not in existing]
    if lessons:
        parts.append("## Lessons\n\n" + "\n".join(f"- {ln}" for ln in lessons))
    return "\n\n".join(parts) + "\n"


def _write_handoff(worktree: str | None, result: dict[str, Any]) -> str | None:
    if not worktree or not Path(worktree).is_dir():
        return None
    path = Path(worktree) / HANDOFF_FILE
    existing = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    path.write_text(handoff_text(result, existing), encoding="utf-8")
    return str(path)


def _note(result: dict[str, Any]) -> str:
    text = f"{result['status']}: {result['summary'].strip()}"
    subs = result.get("subtasks_proposed") or []
    if subs:
        text += "\nproposed subtasks:\n" + "\n".join(
            f"- {s['title']} (scope: {', '.join(s['scope'])})"
            + (f": {s['description']}" if s.get("description") else "") for s in subs)
    return text


@tool("finish", order=90)
def finish(result: dict[str, Any]) -> dict[str, Any]:
    """End your task. result is a contract v1 finish object: schema_version
    "1.0", task_id, status (done | failed | blocked | needs_split), summary,
    files_changed, tests {ran, passed}, lessons, subtasks_proposed, usage
    {input_tokens, output_tokens, estimated}. Commit your work first. done runs
    the declared tests and merges into main; if Cauce refuses (tests, conflict,
    no commits) ok is false and output says why: fix, commit, call finish again.
    failed escalates, blocked releases the task, needs_split records your
    proposed subtasks for Cauce to decide."""
    errors = validate_finish(result)
    if errors:
        return {"ok": False, "errors": errors,
                "hint": "result does not satisfy the finish contract (core/contract/finish.schema.json)"}

    be = backend.get()
    st = be.store
    tid, status = result["task_id"], result["status"]
    task = st.get_task(tid)
    if task is None:
        return {"ok": False, "task_id": tid, "errors": [f"unknown task {tid!r}"]}
    if task.get("status") != "claimed":
        return {"ok": False, "task_id": tid, "errors": [f"task {tid} is {task.get('status')!r}, expected 'claimed'"]}

    try:
        events.emit(tid, "finish", result)
    except Exception:  # noqa: BLE001 - the event log must never block a finish
        pass

    out: dict[str, Any] = {"task_id": tid, "status": status}
    if status == "done":
        out["handoff"] = _write_handoff(be.worktree(tid), result)
        steps = [("finish_task", ["--task-id", tid])]
    elif status == "failed":
        steps = [("task_event", ["escalate", tid, _note(result)])]
    elif status == "blocked":
        steps = [("task_event", ["note", tid, _note(result)]), ("task_event", ["release", tid])]
    else:  # needs_split
        steps = [("task_event", ["note", tid, _note(result)])]

    outputs, ok = [], True
    for name, args in steps:
        proc = be.run_script(name, args)
        outputs.append(output_of(proc))
        if proc.returncode != 0:
            ok = False
            break
    be.resync()
    try:
        invalidate_cache(st, tid)
    except Exception:  # noqa: BLE001
        pass
    after = st.get_task(tid) or {}
    out.update(ok=ok, board_status=after.get("status"), output="\n".join(o for o in outputs if o)[-4000:])
    if not ok:
        try:
            events.emit(tid, "error", {"via": "mcp.finish", "status": status, "output": out["output"][-1500:]})
        except Exception:  # noqa: BLE001
            pass
    return out
