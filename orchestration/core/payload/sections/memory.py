"""``project_memory`` (project-wide lessons, stable across tasks) and
``context.task_memory`` (lessons picked for this task by scripts/memory.py)."""

from __future__ import annotations

from typing import Any

from ..registry import Ctx, register, script


def _is_project_wide(entry: dict[str, Any]) -> bool:
    return not (entry.get("paths") or []) and not (entry.get("kinds") or [])


def _text(entry: dict[str, Any]) -> str:
    return " ".join(str(entry.get("text") or "").split())


def _entries(ctx: Ctx) -> list[dict[str, Any]]:
    return [e for e in ctx.data.get("memory") or [] if isinstance(e, dict) and _text(e)]


@register("project_memory", target="project_memory", budget=700)
def project_memory(ctx: Ctx, budget: int) -> list[str]:
    # Board order, no per-task filtering: same bytes for every task of the project.
    out: list[str] = []
    for e in _entries(ctx):
        t = _text(e)
        if _is_project_wide(e) and t not in out:
            out.append(t)
    return out


@register("task_memory", target="context.task_memory", budget=900)
def task_memory(ctx: Ctx, budget: int) -> list[str]:
    picked = script("memory").relevant_memory(ctx.task, {"memory": _entries(ctx)}, budget=budget)
    out: list[str] = []
    for e in picked:
        t = _text(e)
        if not _is_project_wide(e) and t not in out:  # project-wide ones already lead the payload
            out.append(t)
    return out
