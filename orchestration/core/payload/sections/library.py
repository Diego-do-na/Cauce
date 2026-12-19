"""``library``: cross-project resources for this project's stack.
PLACEHOLDER: B03 fills it.

Contract: return ``[{"id", "kind", "title", "body", "stack"?}]`` or None.
Keep it stable across the project's tasks (it sits before ``task`` in the
payload, inside the cached prefix). If the result depends on something the
(commit, task, board) cache key does not see, such as the library index
version, pass ``cache_key=`` to ``register``. The builder trims to ``budget``."""

from __future__ import annotations

from typing import Any

from ..registry import Ctx, register


@register("library", target="library", budget=1000)
def build(ctx: Ctx, budget: int) -> list[dict[str, Any]] | None:
    return None
