"""``context.graph`` from the persistent graph index. PLACEHOLDER: G03 fills it.

Contract: return ``{"index_commit": str, "slice": str, "impact": [str],
"modules": [{"path", "summary"}]}`` or None when the index can't answer for
this task (then sections/context_pack.py's lower-priority fallback is used).
Priority 10 beats the fallback's 0. The builder trims to ``budget``."""

from __future__ import annotations

from typing import Any

from ..registry import Ctx, register


@register("graph", target="context.graph", budget=2000, priority=10)
def build(ctx: Ctx, budget: int) -> dict[str, Any] | None:
    return None
