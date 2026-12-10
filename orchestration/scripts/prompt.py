"""
prompt.py: builds the initial prompt an agent receives for a task.

This is where agents get correlated and where the context window is spent,
so the order is deliberate:

  1. RULES: identical for every task and every agent. It comes first so
     providers that cache prompt prefixes (Claude, and others) reuse it
     across all the agents of the fleet instead of paying for it again.
  2. PROJECT MEMORY: only the lessons relevant to this task's paths/kind
     (memory.py), within a small budget.
  3. CODE MAP: signatures of what dependencies built and of the files in
     scope (context_pack.py), so the agent does not explore blindly.
  4. HANDOFFS from the tasks it depends on: the distilled interface card if
     there is one, else files, commits and the previous agent's notes.
  5. WHO ELSE IS WORKING right now and on which paths.
  6. THE TASK itself (title, description, scope, declared tests): last,
     where it gets the most attention.
  7. RETRY / CHECKPOINT context when this is not the first session.

Pure apart from reading files under `root` for the code map. work.sh and
autopilot.sh both get it through agent_cmd.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

HANDOFF_FILE = ".cauce-handoff.md"

MAX_NOTES_CHARS = 1500
MAX_FILES = 20
MAX_FAILURE_CHARS = 2000
MAX_CHECKPOINT_CHARS = 3000

RULES = f"""# Working rules (Cauce)
You are one of several coding agents working in parallel on the same repo, each in its own git worktree and branch. Cauce merges your branch into main when you finish.
1. Touch only the paths in "Your scope". If you truly need another path, stop and say so; do not edit it.
2. Never edit paths another agent is working on (listed below when there are any).
3. Build on what is already there: read the code map and the handoffs below before exploring; call existing functions instead of rewriting them.
4. Commit your real work in small commits on this branch. Never commit secrets or .env files.
5. TEST POLICY: do NOT run the full test suite (a bare `pytest` over tests/). Run only the declared tests plus any existing test file that covers a module you changed (grep for the module name). Docker marked tests only when the task touches the sandbox. Say in your report which tests you ran and which you did not.
6. Before you finish, write `{HANDOFF_FILE}` at the root of this worktree (it is git ignored: do NOT commit it). Keep it short:
   what you built; the functions, endpoints or files others will call (with signatures); anything left undone;
   and a "## Lessons" section with one line per thing EVERY future agent on this project should know
   (conventions, traps, commands that work). Cauce passes the handoff to dependent tasks and the lessons to the shared project memory."""


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 20].rstrip() + "\n... (truncated)"


def _memory_section(task: dict[str, Any], data: dict[str, Any]) -> str:
    from memory import relevant_memory  # local import keeps this module light for tests
    items = relevant_memory(task, data)
    if not items:
        return ""
    return "## Project memory (lessons earlier agents left)\n" + "\n".join(f"* {e['text']}" for e in items)


def _dep_section(task: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> str:
    deps = [by_id[d] for d in task.get("depends_on") or [] if d in by_id]
    if not deps:
        return ""
    out = ["## What the tasks you build on actually did",
           "These are finished and merged into main, so their code is already in your worktree."]
    for dep in deps:
        if dep.get("status") != "done":
            out.append(f"\n### {dep['id']}: {dep.get('title', '')} (NOT finished yet: its code is not in main)")
            continue
        h = dep.get("handoff") or {}
        who = dep.get("agent") or dep.get("owner") or "someone"
        out.append(f"\n### {dep['id']}: {dep.get('title', '')} (by {who})")
        card = h.get("card") or ""
        if card:
            out.append(_clip(card, MAX_NOTES_CHARS))
            continue
        files = h.get("files") or []
        if files:
            shown = ", ".join(files[:MAX_FILES])
            more = f" and {len(files) - MAX_FILES} more" if len(files) > MAX_FILES else ""
            out.append(f"Files changed: {shown}{more}")
        else:
            out.append(f"Scope: {', '.join(dep.get('scope') or [])}")
        commits = h.get("commits") or []
        if commits:
            out.append("Commits: " + " | ".join(commits[:6]))
        notes = h.get("notes") or ""
        if notes:
            out.append("Notes left by that agent:\n" + _clip(notes, MAX_NOTES_CHARS))
    return "\n".join(out)


def _parallel_section(task: dict[str, Any], data: dict[str, Any]) -> str:
    others = [t for t in data.get("tasks", [])
              if t.get("status") == "claimed" and t.get("id") != task.get("id")]
    if not others:
        return ""
    out = ["## Other agents working in parallel right now (do NOT edit their paths)"]
    for t in others:
        who = t.get("owner") or "?"
        out.append(f"* {t['id']} ({who}): {t.get('title', '')}; paths: {', '.join(t.get('scope') or [])}")
    return "\n".join(out)


def _task_section(task: dict[str, Any]) -> str:
    parts = [f"# Your task: {task['id']}: {task.get('title', '')}", str(task.get("description") or "").strip()]
    scope = task.get("scope") or []
    if scope:
        parts.append("## Your scope\nTouch only these paths: " + ", ".join(scope))
    test_paths = task.get("test_paths") or []
    if test_paths:
        listed = "\n".join(f"  {p}" for p in test_paths)
        parts.append("## Declared tests\nBefore finishing, run and satisfy these (finish will re-run them and "
                     f"refuse to merge if they fail):\n{listed}")
    return "\n\n".join(p for p in parts if p)


def _retry_section(task: dict[str, Any], include_checkpoint: bool) -> str:
    out: list[str] = []
    attempts = int(task.get("attempts") or 0)
    if attempts:
        out += [f"## This is attempt {attempts + 1}",
                "A previous attempt did not make it. The work already committed on this branch is kept;",
                "start by reading `git log` and `git diff main` here, then fix what failed."]
        failure = task.get("last_failure") or ""
        if failure:
            out.append("Last failure:\n" + _clip(failure, MAX_FAILURE_CHARS))
    cp = task.get("checkpoint") or {}
    if include_checkpoint and cp.get("text"):
        out += ["## Checkpoint from the previous session on this task",
                "Continue from here; do not redo what is listed as done.",
                _clip(cp["text"], MAX_CHECKPOINT_CHARS)]
    return "\n".join(out)


def build_prompt(task: dict[str, Any], data: dict[str, Any], root: Path | str | None = None,
                 include_checkpoint: bool = True) -> str:
    by_id = {t["id"]: t for t in data.get("tasks", []) if "id" in t}
    sections = [RULES, _memory_section(task, data)]
    if root is not None:
        from context_pack import build_context_pack  # noqa: PLC0415
        sections.append(build_context_pack(task, data, Path(root)))
    sections += [
        _dep_section(task, by_id),
        _parallel_section(task, data),
        _task_section(task),
        _retry_section(task, include_checkpoint),
    ]
    return "\n\n".join(s for s in sections if s)
