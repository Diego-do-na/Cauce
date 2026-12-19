"""Fallback for ``context.graph`` until the graph index exists (G03 registers
the real one with a higher priority in sections/graph.py).

Uses scripts/context_pack.py's model-free code map (signatures of the
dependencies' files and of the task's scope) as the ``slice``; ``impact`` and
``modules`` stay empty because nothing here knows the call graph."""

from __future__ import annotations

from typing import Any

from ..registry import Ctx, register, script


@register("context_pack", target="context.graph", budget=2000, priority=0)
def build(ctx: Ctx, budget: int) -> dict[str, Any] | None:
    if ctx.root is None or not ctx.root.is_dir():
        return None
    text = script("context_pack").build_context_pack(ctx.task, ctx.data, ctx.root, budget=max(budget - 120, 200))
    if not text:
        return None
    return {"index_commit": ctx.commit, "slice": text, "impact": [], "modules": []}
