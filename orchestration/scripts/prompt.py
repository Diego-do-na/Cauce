"""
prompt.py: builds the initial prompt an agent receives for a task.

This is where agents get correlated. Before Cauce v2 an agent saw only its
own title + description. Now it also sees:

  1. HANDOFFS from the tasks it depends on: which files they changed, their
     commit subjects and the notes the previous agent left behind
     (.cauce-handoff.md, captured by finish_task.py). The next agent starts
     from what was actually built, not from a guess.
  2. WHO ELSE IS WORKING right now and on which paths, so it does not wander
     into a file another agent has open.
  3. Its own SCOPE, spelled out.
  4. RETRY CONTEXT when a previous attempt failed (tests, merge conflict or
     a human asked for another pass), including the failure output.
  5. The declared tests, the test policy, and the instruction to leave its
     own handoff for whoever comes next.

Pure (board dict in, string out) so it is unit tested. work.sh and
autopilot.sh both get it through agent_cmd.py, so the two can never drift
apart again.
"""

from __future__ import annotations

from typing import Any

HANDOFF_FILE = ".cauce-handoff.md"

MAX_NOTES_CHARS = 1500
MAX_FILES = 20
MAX_FAILURE_CHARS = 2000


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 20].rstrip() + "\n... (truncated)"


def _dep_section(task: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> str:
    deps = [by_id[d] for d in task.get("depends_on") or [] if d in by_id]
    if not deps:
        return ""
    out = ["## What the tasks you build on actually did",
           "These are finished and merged into main, so their code is already in your worktree.",
           "Read their files before writing anything that touches the same ideas."]
    for dep in deps:
        h = dep.get("handoff") or {}
        who = dep.get("agent") or dep.get("owner") or "someone"
        if dep.get("status") != "done":
            out.append(f"\n### {dep['id']}: {dep.get('title', '')} (NOT finished yet: its code is not in main)")
            continue
        out.append(f"\n### {dep['id']}: {dep.get('title', '')} (by {who})")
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
    out = ["## Other agents working in parallel right now",
           "Do NOT edit their paths. If you truly need one, stop and say so instead."]
    for t in others:
        who = t.get("owner") or "?"
        out.append(f"* {t['id']} ({who}): {t.get('title', '')}; paths: {', '.join(t.get('scope') or [])}")
    return "\n".join(out)


def _retry_section(task: dict[str, Any]) -> str:
    attempts = int(task.get("attempts") or 0)
    if not attempts:
        return ""
    out = [f"## This is attempt {attempts + 1}",
           "A previous attempt did not make it. The work already committed on this branch is kept;",
           "start by reading `git log` and `git diff main` here, then fix what failed."]
    failure = task.get("last_failure") or ""
    if failure:
        out.append("Last failure:\n" + _clip(failure, MAX_FAILURE_CHARS))
    return "\n".join(out)


def build_prompt(task: dict[str, Any], data: dict[str, Any]) -> str:
    by_id = {t["id"]: t for t in data.get("tasks", []) if "id" in t}
    parts = [f"# {task['id']}: {task.get('title', '')}", str(task.get("description") or "").strip()]

    scope = task.get("scope") or []
    if scope:
        parts.append("## Your scope\nTouch only these paths: " + ", ".join(scope))

    for section in (_retry_section(task), _dep_section(task, by_id), _parallel_section(task, data)):
        if section:
            parts.append(section)

    test_paths = task.get("test_paths") or []
    if test_paths:
        listed = "\n".join(f"  {p}" for p in test_paths)
        parts.append(
            "## Declared tests\nBefore finishing, run and satisfy these (finish will re-run them and "
            f"refuse to merge if they fail):\n{listed}"
        )
    declared = "the declared tests above plus " if test_paths else ""
    parts.append(
        "TEST POLICY: do NOT run the full test suite (a bare `pytest` over tests/). Run only "
        f"{declared}any existing test file that covers a module you changed (find them with grep on "
        "the module name). Docker-marked tests only when the task touches the sandbox. The owner runs the "
        "full suite at checkpoints; say in your report which tests you ran and which you did not."
    )
    parts.append(
        "## Leave a handoff\n"
        f"Before you finish, write `{HANDOFF_FILE}` at the root of this worktree (it is git-ignored: do NOT "
        "commit it). Keep it short: what you built, the functions/endpoints/files others will call, any "
        "decision or gotcha the next agent must know, and anything left undone. Cauce passes it to every "
        "task that depends on this one. Commit your real work in small commits on this branch."
    )
    return "\n\n".join(p for p in parts if p)
