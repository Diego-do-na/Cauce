"""next_task: claim (or resume) a task and return its contract v1 payload."""

from __future__ import annotations

from typing import Any

from ... import events
from ...payload import build_task_payload
# Workaround: core.payload's __init__ exports a `sections()` function that shadows
# its `sections/` subpackage, so registry.load_sections() fails ('function' has no
# __path__) unless the subpackage was imported first. Importing it here rebinds
# the attribute to the package. Remove once core.payload stops re-exporting it.
from ...payload.sections import rules as _rules  # noqa: E402,F401
from .. import backend
from ..backend import output_of
from ..registry import tool


def _claimed_by(st, owner: str) -> list[dict[str, Any]]:
    mine = [t for t in st.list_tasks("claimed") if str(t.get("owner") or "") == owner]
    return sorted(mine, key=lambda t: str(t.get("claimed_at") or ""), reverse=True)


@tool("next_task", order=10)
def next_task(agent: str | None = None, owner: str | None = None,
              task_id: str | None = None) -> dict[str, Any]:
    """Start here. Returns your task as a contract v1 payload (rules, memory,
    library, task, context, claim). If you already hold a claimed task it is
    returned again (resume); otherwise Cauce claims the best eligible one for
    you. Work only inside task.scope, in claim.worktree, on claim.branch, then
    call finish. Pass agent (claude, codex, opencode...) so Cauce routes and
    names you correctly; task_id fetches a task already claimed for you.
    When nothing is eligible returns {"task": null, "reason": ...}."""
    be = backend.get()
    st = be.store
    who = be.owner(owner, agent)

    if task_id:
        task = st.get_task(task_id)
        if task is None:
            raise ValueError(f"unknown task {task_id!r}")
        if task.get("status") != "claimed":
            raise ValueError(f"task {task_id} is {task.get('status')!r}; only claimed tasks have a payload. "
                             "Call next_task without task_id to claim one.")
        resumed = True
    else:
        mine = _claimed_by(st, who)
        resumed = bool(mine)
        if not mine:
            proc = be.run_script("claim_task", ["--owner", who])
            be.resync()
            if proc.returncode != 0:
                return {"task": None, "owner": who, "reason": output_of(proc) or "claim failed"}
            mine = _claimed_by(st, who)
            if not mine:
                return {"task": None, "owner": who,
                        "reason": "claim_task.py succeeded but no claimed task for this owner is on the board"}
        task = mine[0]

    tid = str(task["id"])
    claim: dict[str, Any] = {}
    wt = be.worktree(tid)
    if wt:
        claim["worktree"] = wt
    if agent and not task.get("agent"):
        claim["agent"] = agent
    payload = build_task_payload(task, store=st, claim=claim or None)
    try:
        events.emit(tid, "session_start", {"owner": payload["claim"]["owner"], "agent": agent,
                                           "resumed": resumed, "via": "mcp"})
    except Exception:  # noqa: BLE001 - the event log must never block a claim
        pass
    return payload
