"""``library``: cross-project resources for this task's stack.

Selection lives in ``core.library.deliver`` (stack inferred from the task's
scope and text, ranked by stack/tag overlap, trimmed to ``budget`` characters).
Returns None when there is no library or nothing matches; the contract's
``library`` is then ``[]``. The cache key is the library's content hashes, so
editing a resource invalidates the cached payload."""

from __future__ import annotations

from typing import Any

from ...library import deliver
from ..registry import Ctx, register


@register("library", target="library", budget=3000,
          cache_key=lambda ctx: deliver.index_version(ctx.root))
def build(ctx: Ctx, budget: int) -> list[dict[str, Any]] | None:
    items = deliver.deliver(ctx.root, ctx.task, budget=budget)
    return items or None
