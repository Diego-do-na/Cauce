"""Trim payload values to a character budget (size = serialized JSON length).

Shrinking keeps the value's shape, so a trimmed value validates exactly like
the original: strings are clipped (never to empty), lists lose items from the
end, dicts shrink their largest child first.
"""

from __future__ import annotations

import json
from typing import Any

MARKER = " …(truncated)"


def size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def clip(text: str, budget: int) -> str:
    if size(text) <= budget:
        return text
    n = max(budget - len(MARKER) - 2, 0)
    while n > 0:
        out = text[:n].rstrip() + MARKER
        over = size(out) - budget
        if over <= 0:
            return out
        n -= max(over, 1)
    return text[:1] + MARKER if text else text


def fit(value: Any, budget: int) -> Any:
    """Return ``value`` shrunk so ``size(result) <= budget`` where possible."""
    if value is None or size(value) <= budget:
        return value
    if isinstance(value, str):
        return clip(value, budget)
    if isinstance(value, list):
        out: list[Any] = []
        used = 2  # []
        for item in value:
            sep = 2 if out else 0  # json.dumps separates items with ", "
            cost = size(item) + sep
            if used + cost <= budget:
                out.append(item)
                used += cost
                continue
            room = budget - used - sep
            if room >= 120 and isinstance(item, (str, dict)):  # worth a clipped last item
                out.append(fit(item, room))
            break
        return out
    if isinstance(value, dict):
        out_d = dict(value)
        while size(out_d) > budget:
            shrinkable = [(size(v), k) for k, v in out_d.items() if isinstance(v, (str, list, dict)) and size(v) > 3]
            if not shrinkable:
                break
            child_size, key = max(shrinkable)
            new = fit(out_d[key], max(child_size - (size(out_d) - budget), 1))
            if size(new) >= child_size:
                break
            out_d[key] = new
        return out_d
    return value
