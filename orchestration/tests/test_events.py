import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import events


@pytest.fixture(autouse=True)
def logs(tmp_path, monkeypatch):
    directory = tmp_path / "events"
    monkeypatch.setattr(events, "EVENTS_DIR", directory)
    return directory


def test_jsonl_and_incremental_read(logs):
    assert events.read("C05") == ([], 0)
    assert not logs.exists()
    data = {"text": "línea\n二", "args": [1, True, None]}
    cursor = events.emit("C05", "message", data)
    path = logs / "C05.jsonl"
    raw = path.read_bytes()
    assert cursor == len(raw)
    assert raw.endswith(b"\n") and raw.count(b"\n") == 1
    record = json.loads(raw)
    assert datetime.fromisoformat(record["ts"]).utcoffset() == timedelta(0)
    assert record == dict(ts=record["ts"], task_id="C05", type="message", data=data)
    assert events.read("C05") == ([record], cursor)
    events.emit("C06", "tool", {})
    assert events.read("C05", cursor) == ([], cursor)
    end = events.emit("C05", "finish", {"ok": True})
    batch, next_cursor = events.read("C05", since=cursor)
    assert [item["type"] for item in batch] == ["finish"]
    assert next_cursor == end == path.stat().st_size


def test_event_types_and_invalid_payloads():
    kinds = ["session_start", "tool", "message", "test", "commit", "finish", "error"]
    for kind in kinds:
        events.emit("T-1.a_b", kind, {})
    with pytest.raises(ValueError):
        events.emit("T-1.a_b", "unknown", {})
    with pytest.raises(ValueError):
        events.emit("T-1.a_b", "test", float("nan"))
    assert [item["type"] for item in events.read("T-1.a_b")[0]] == kinds


@pytest.mark.parametrize("task", ["", "../escape", "/abs", "a/b", "x\n"])
def test_invalid_task(task, logs):
    with pytest.raises(ValueError):
        events.emit(task, "message", {})
    with pytest.raises(ValueError):
        events.read(task)
    assert not logs.exists()


def test_cursor_boundary():
    end = events.emit("C05", "message", "ñ")
    for invalid in (-1, 1, end + 1, 1.5):
        with pytest.raises(ValueError):
            events.read("C05", invalid)


def test_interrupted_append(logs):
    cursor = events.emit("C05", "test", {})
    with (logs / "C05.jsonl").open("ab") as log:
        log.write(b'{"data":"' + b"x" * 5000 + b"\xc3")
    assert events.read("C05", cursor) == ([], cursor)
    end = events.emit("C05", "error", "retry")
    batch, current = events.read("C05", cursor)
    assert current == end
    assert [item["data"] for item in batch] == ["retry"]
    assert len(events.read("C05")[0]) == 2


def test_concurrent_appends():
    def write(i):
        return events.emit("C05", "tool", {"i": i, "body": "a" * 16000})

    with ThreadPoolExecutor(max_workers=8) as pool:
        offsets = list(pool.map(write, range(40)))
    batch, end = events.read("C05")
    assert end == max(offsets)
    assert sorted(item["data"]["i"] for item in batch) == list(range(40))
    assert [offsets[item["data"]["i"]] for item in batch] == sorted(offsets)


@pytest.mark.parametrize("task", [None, "C05"])
def test_live_follow(task, monkeypatch):
    cursor = events.emit("C05", "session_start", {})
    stream = events.tail(task, since=cursor if task else 0)
    if task is None:
        assert next(stream)["type"] == "session_start"

    polls = []

    def on_poll(interval):
        assert interval == 0.25
        assert not polls, "missed event"
        polls.append(interval)
        events.emit(task or "C06", "tool", {"tool": "grep"})

    monkeypatch.setattr(events.time, "sleep", on_poll)
    record = next(stream)
    assert record["type"] == "tool"
    assert record["task_id"] == (task or "C06")
    stream.close()
