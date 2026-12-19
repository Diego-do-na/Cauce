"""Tests for boss-dashboard live SSE stream (/api/events/stream) and task view."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("CAUCE_NO_DOTENV", "1")

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
ORCH_ROOT = DASHBOARD_DIR.parent
if str(ORCH_ROOT) not in sys.path:
    sys.path.insert(0, str(ORCH_ROOT))

from core import events  # noqa: E402


def _load_dashboard_app():
    spec = importlib.util.spec_from_file_location("boss_dashboard_app", DASHBOARD_DIR / "app.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dashboard_app = _load_dashboard_app()


@pytest.fixture(autouse=True)
def isolated_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "events"
    monkeypatch.setattr(events, "EVENTS_DIR", directory)
    monkeypatch.setattr(dashboard_app, "SSE_POLL_INTERVAL_S", 0.02)
    monkeypatch.setattr(dashboard_app, "SSE_HEARTBEAT_S", 5.0)
    return directory


@pytest.fixture()
def client() -> TestClient:
    return TestClient(dashboard_app.app)


def _iter_sse_frames(lines: Iterator[str]) -> Iterator[tuple[str | None, dict[str, Any]]]:
    """Parse SSE text lines into (event_id, parsed_json_payload) tuples."""
    event_id: str | None = None
    data_lines: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if data_lines:
                yield event_id, json.loads("\n".join(data_lines))
                event_id = None
                data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("id:"):
            event_id = line[3:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    if data_lines:
        yield event_id, json.loads("\n".join(data_lines))


def test_replay_single_task_and_cursor_resume(client: TestClient) -> None:
    events.emit("C08", "session_start", {"agent": "claude", "model": "sonnet"})
    cursor_after_two = events.emit("C08", "tool", {"agent": "claude", "name": "Edit"})
    events.emit("C09", "message", {"agent": "codex", "text": "other task"})

    resp = client.get("/api/events/stream", params={"task_id": "C08", "follow": "false"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["cache-control"] == "no-cache"

    frames = list(_iter_sse_frames(iter(resp.text.splitlines())))
    assert [ev["type"] for _, ev in frames] == ["session_start", "tool"]
    assert all(ev["task_id"] == "C08" for _, ev in frames)
    last_id = frames[-1][0]
    assert last_id == str(cursor_after_two)

    cursor_after_three = events.emit("C08", "test", {"agent": "claude", "status": "passed"})
    resp2 = client.get(
        "/api/events/stream",
        params={"task_id": "C08", "since": int(last_id), "follow": "false"},
    )
    assert resp2.status_code == 200
    frames2 = list(_iter_sse_frames(iter(resp2.text.splitlines())))
    assert len(frames2) == 1
    assert frames2[0][1]["type"] == "test"
    assert frames2[0][0] == str(cursor_after_three)

    events.emit("C08", "finish", {"agent": "claude", "status": "success"})
    resp3 = client.get(
        "/api/events/stream",
        params={"task_id": "C08", "follow": "false"},
        headers={"Last-Event-ID": str(cursor_after_three)},
    )
    assert resp3.status_code == 200
    frames3 = list(_iter_sse_frames(iter(resp3.text.splitlines())))
    assert [ev["type"] for _, ev in frames3] == ["finish"]


def test_replay_all_tasks(client: TestClient) -> None:
    events.emit("C08", "session_start", {"agent": "claude"})
    events.emit("C09", "tool", {"agent": "codex", "name": "Bash"})

    resp = client.get("/api/events/stream", params={"follow": "false"})
    assert resp.status_code == 200
    frames = list(_iter_sse_frames(iter(resp.text.splitlines())))
    assert len(frames) == 2
    assert {ev["task_id"] for _, ev in frames} == {"C08", "C09"}
    # Multi-task stream does not emit single-task byte offsets as SSE ids.
    assert all(ev_id is None for ev_id, _ in frames)


def test_live_stream_single_task_receives_new_events(client: TestClient) -> None:
    events.emit("C08", "session_start", {"agent": "claude"})

    received: list[tuple[str | None, dict[str, Any]]] = []
    started = time.monotonic()

    with client.stream("GET", "/api/events/stream", params={"task_id": "C08"}) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        frames = _iter_sse_frames(resp.iter_lines())

        first = next(frames)
        received.append(first)
        assert first[1]["type"] == "session_start"

        # Emit an event for another task (must be filtered out) and one for C08.
        events.emit("C09", "tool", {"agent": "codex", "name": "ignored"})
        expected_cursor = events.emit("C08", "tool", {"agent": "claude", "name": "Read"})

        second = next(frames)
        received.append(second)

    elapsed = time.monotonic() - started
    assert elapsed < 2.0
    assert received[1][1]["task_id"] == "C08"
    assert received[1][1]["type"] == "tool"
    assert received[1][1]["data"]["name"] == "Read"
    assert received[1][0] == str(expected_cursor)


def test_live_stream_all_tasks_picks_up_new_task_logs(client: TestClient) -> None:
    def emit_later() -> None:
        time.sleep(0.05)
        events.emit("T001", "session_start", {"agent": "claude"})
        events.emit("T002", "message", {"agent": "opencode", "text": "working"})

    writer = threading.Thread(target=emit_later, daemon=True)
    writer.start()

    got: list[dict[str, Any]] = []
    with client.stream("GET", "/api/events/stream") as resp:
        assert resp.status_code == 200
        frames = _iter_sse_frames(resp.iter_lines())
        got.append(next(frames)[1])
        got.append(next(frames)[1])

    writer.join(timeout=2.0)
    assert {(ev["task_id"], ev["type"]) for ev in got} == {
        ("T001", "session_start"),
        ("T002", "message"),
    }


def test_invalid_params_and_stale_last_event_id(client: TestClient) -> None:
    events.emit("C08", "message", {"text": "hello"})

    assert client.get("/api/events/stream", params={"task_id": "../escape"}).status_code == 400
    assert client.get("/api/events/stream", params={"task_id": "C08", "since": -1}).status_code == 400
    assert client.get("/api/events/stream", params={"since": 10}).status_code == 400
    assert client.get("/api/events/stream", params={"task_id": "C08", "since": 1}).status_code == 400

    # Stale Last-Event-ID header recovers from 0 instead of erroring.
    resp = client.get(
        "/api/events/stream",
        params={"task_id": "C08", "follow": "false"},
        headers={"Last-Event-ID": "999999"},
    )
    assert resp.status_code == 200
    frames = list(_iter_sse_frames(iter(resp.text.splitlines())))
    assert len(frames) == 1
    assert frames[0][1]["data"]["text"] == "hello"


def test_heartbeat_comment_when_idle(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dashboard_app, "SSE_POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(dashboard_app, "SSE_HEARTBEAT_S", 0.03)

    comments: list[str] = []
    with client.stream("GET", "/api/events/stream", params={"task_id": "C08"}) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if line.startswith(":"):
                comments.append(line)
                if line == ": ping":
                    break

    assert ": connected" in comments
    assert ": ping" in comments


def test_dashboard_html_exposes_sse_and_per_task_view(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert "/api/events/stream" in html
    assert "EventSource" in html
    assert "live-tabs" in html
    assert "live-feed" in html
    assert "drawer-events-feed" in html
