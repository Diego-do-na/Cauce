"""library: look up the collective library by stack, kind and tags."""

from __future__ import annotations

from typing import Any

from .. import backend
from ..registry import tool


@tool("library", order=60)
def library(stack: list[str] | None = None, kind: str | None = None,
            tags: list[str] | None = None, task_id: str | None = None,
            limit: int = 5) -> dict[str, Any]:
    """Optional: fetch cross-project resources (checklists, patterns,
    templates, postmortems) from the collective library. Give stack/tags
    (e.g. ["python"], ["testing"]) and/or kind; with task_id and no stack, the
    stack is inferred from that task. Returns {count, items:[{id, kind, title,
    body, stack}]}."""
    from ...library import deliver  # noqa: PLC0415

    be = backend.get()
    task = None
    if task_id:
        task = be.store.get_task(task_id)
        if task is None:
            raise ValueError(f"unknown task {task_id!r}")
    if not (stack or kind or tags or task):
        raise ValueError("give stack, kind, tags or task_id")
    items = deliver.deliver(be.root, task, stack=stack, kind=kind, tags=tags,
                            limit=max(1, int(limit)))
    return {"count": len(items), "items": items}
