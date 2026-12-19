"""board and remember: read the task board, add a lesson to project memory."""

from __future__ import annotations

from typing import Any

from .. import backend
from ..backend import output_of
from ..registry import tool


def _row(t: dict[str, Any]) -> dict[str, Any]:
    return {"id": t.get("id"), "title": t.get("title"), "status": t.get("status"),
            "owner": t.get("owner"), "depends_on": t.get("depends_on") or [],
            "scope": t.get("scope") or []}


@tool("board", order=40)
def board(status: str | None = None) -> dict[str, Any]:
    """Optional: the task board. Counts per status, ids eligible to claim now,
    and every task (id, title, status, owner, depends_on, scope), filtered by
    status (todo, claimed, done) when given."""
    st = backend.get().store
    return {"counts": st.status_counts(),
            "eligible": [t["id"] for t in st.eligible_tasks()],
            "tasks": [_row(t) for t in st.list_tasks(status)]}


@tool("remember", order=70)
def remember(text: str, paths: list[str] | None = None, kinds: list[str] | None = None) -> dict[str, Any]:
    """Optional: save a lesson every future agent should know to the shared
    project memory (one line, a convention or a trap, not a status update).
    paths scopes it to files/directories; kinds to task kinds. Lessons in your
    finish result are saved automatically; use this for anything mid-task."""
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("text is empty")
    be = backend.get()
    args = ["remember", text]
    for p in paths or []:
        args += ["--path", p]
    for k in kinds or []:
        args += ["--kind", k]
    proc = be.run_script("memory", args)
    be.resync()
    return {"ok": proc.returncode == 0, "output": output_of(proc)}
