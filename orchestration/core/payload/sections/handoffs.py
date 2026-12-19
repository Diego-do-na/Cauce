"""``context.deps_handoffs``: one summary per dependency, from the handoff
finish_task.py stored on it (interface card first, else files/commits/notes)."""

from __future__ import annotations

from typing import Any

from ..fit import clip
from ..registry import Ctx, register

MAX_FILES = 20


def summarize(dep: dict[str, Any]) -> str:
    if dep.get("status") != "done":
        return "NOT finished yet: its code is not in main."
    h = dep.get("handoff") or {}
    who = dep.get("agent") or dep.get("owner")
    head = f"{dep.get('title') or dep['id']}" + (f" (by {who})" if who else "")
    card = str(h.get("card") or "").strip()
    if card:
        return f"{head}\n{card}"
    parts = [head]
    files = h.get("files") or []
    if files:
        more = f" and {len(files) - MAX_FILES} more" if len(files) > MAX_FILES else ""
        parts.append("Files changed: " + ", ".join(files[:MAX_FILES]) + more)
    else:
        parts.append("Scope: " + ", ".join(dep.get("scope") or []))
    commits = h.get("commits") or []
    if commits:
        parts.append("Commits: " + " | ".join(commits[:6]))
    notes = str(h.get("notes") or "").strip()
    if notes:
        parts.append("Notes:\n" + notes)
    return "\n".join(parts)


@register("deps_handoffs", target="context.deps_handoffs", budget=1600)
def build(ctx: Ctx, budget: int) -> list[dict[str, str]]:
    by_id = ctx.by_id
    deps: list[str] = []
    for d in ctx.task.get("depends_on") or []:
        if str(d) not in deps:
            deps.append(str(d))
    if not deps:
        return []
    # Even split so the last dependency is not starved by the first one's notes.
    per = max(budget // len(deps) - 40, 120)  # 40 ~ {"task": "<id>", "summary": } + ", "
    out = []
    for dep_id in deps:
        dep = by_id.get(dep_id)
        summary = summarize(dep) if dep else "Unknown task: not on the board."
        out.append({"task": dep_id, "summary": clip(summary, per)})
    return out
