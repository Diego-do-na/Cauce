"""Per-task JSONL logs. Cursors are byte offsets immediately after a newline."""

from __future__ import annotations

import fcntl
import json
import re
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from core.contract import load_schema

EVENTS_DIR = Path(__file__).resolve().parents[2] / "state" / "events"
EVENT_TYPES = frozenset({"session_start", "tool", "message", "test", "commit", "finish", "error"})
_TASK_ID = re.compile(load_schema("finish")["properties"]["task_id"]["pattern"])


def _path(task_id: str) -> Path:
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise ValueError("invalid task_id")
    return EVENTS_DIR / f"{task_id}.jsonl"


def _discard_partial_line(log: BinaryIO) -> None:
    """Repair an interrupted append without rescanning the whole log."""
    size = end = log.seek(0, 2)
    while end:
        start = max(0, end - 4096)
        log.seek(start)
        chunk = log.read(end - start)
        newline = chunk.rfind(b"\n")
        if newline >= 0:
            end = start + newline + 1
            break
        end = start
    if end != size:
        log.truncate(end)
        log.seek(end)


def emit(task_id: str, type: str, data: Any) -> int:
    """Append a JSON event and return the cursor after it."""
    path = _path(task_id)
    if type not in EVENT_TYPES:
        raise ValueError(f"unknown event type: {type!r}")
    event = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "task_id": task_id,
        "type": type,
        "data": data,
    }
    line = json.dumps(event, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        _discard_partial_line(log)
        log.write(line)
        log.flush()
        return log.tell()


def read(task_id: str, since: int = 0) -> tuple[list[dict], int]:
    """Return (complete events, next cursor). Start at 0 or a previous cursor."""
    path = _path(task_id)
    if not isinstance(since, int) or since < 0:
        raise ValueError("expected a nonnegative byte cursor")
    try:
        log = path.open("rb")
    except FileNotFoundError:
        return [], since

    with log:
        fcntl.flock(log, fcntl.LOCK_SH)
        if since:
            log.seek(since - 1)
            if log.read(1) != b"\n":
                raise ValueError("cursor is not at a line boundary")
        raw = log.read()
    complete = raw[:raw.rfind(b"\n") + 1]
    return [json.loads(line) for line in complete.splitlines()], since + len(complete)


def tail(task_id: str | None = None, since: int = 0, *, poll_interval: float = 0.25) -> Iterator[dict]:
    """Replay then follow one task, or all tasks (including new ones) from zero.

    Ordering and cursors are per task. No file lock is held while yielding.
    """
    if task_id is None and since:
        raise ValueError("a nonzero cursor requires a task_id")
    if poll_interval <= 0:
        raise ValueError("poll_interval must be positive")
    cursors = {}
    while True:
        tasks = [task_id] if task_id is not None else (
            p.stem for p in EVENTS_DIR.glob("*.jsonl") if _TASK_ID.fullmatch(p.stem)
        )
        for task in tasks:
            batch, cursors[task] = read(task, cursors.get(task, since))
            yield from batch
        time.sleep(poll_interval)
