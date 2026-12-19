"""report and events: write to / read from a task's live event log (core.events)."""

from __future__ import annotations

from typing import Any

from ... import events as log
from ..registry import tool

REPORT_TYPES = sorted(log.EVENT_TYPES - {"session_start", "finish"})


@tool("report", order=50)
def report(task_id: str, message: str, type: str = "message",
           data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Optional: tell humans and the dashboard what you are doing. type is one
    of message, tool, test, commit, error. data adds structured fields (e.g.
    {"passed": true} for a test). Returns the log cursor after the event."""
    if type not in REPORT_TYPES:
        raise ValueError(f"type must be one of {REPORT_TYPES}; session_start and finish are emitted by Cauce")
    payload = {"message": message}
    if data:
        payload.update({k: v for k, v in data.items() if k != "message"})
    return {"task_id": task_id, "cursor": log.emit(task_id, type, payload)}


@tool("events", order=60)
def events(task_id: str, since: int = 0, limit: int = 100) -> dict[str, Any]:
    """Optional: read a task's event log from cursor since (0 = start). Returns
    at most the last limit events plus the cursor to pass next time (it is a
    byte offset valid only for this same task_id)."""
    evs, cursor = log.read(task_id, since)
    limit = max(1, int(limit))
    return {"task_id": task_id, "events": evs[-limit:], "cursor": cursor,
            "skipped": max(0, len(evs) - limit)}
