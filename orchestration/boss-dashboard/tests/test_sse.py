"""Tests for boss-dashboard live SSE stream (/api/events/stream) and task view."""

from __future__ import annotations

import asyncio
import codecs
import importlib.util
import json
import os
import queue
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import pytest

try:
    from fastapi.testclient import TestClient as _FastAPITestClient
except (ImportError, RuntimeError):
    _FastAPITestClient = None


class _CaseInsensitiveHeaders:
    def __init__(self, raw_headers: list[tuple[bytes, bytes]]) -> None:
        self._items: dict[str, str] = {}
        for k, v in raw_headers:
            key = k.decode("latin-1").lower()
            val = v.decode("latin-1")
            self._items[key] = f"{self._items[key]}, {val}" if key in self._items else val

    def __getitem__(self, key: str) -> str:
        return self._items[key.lower()]

    def get(self, key: str, default: str | None = None) -> str | None:
        return self._items.get(key.lower(), default)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key.lower() in self._items


class _BufferedResponse:
    def __init__(self, status_code: int, headers: _CaseInsensitiveHeaders, body: bytes) -> None:
        self.status_code = status_code
        self.headers = headers
        self.content = body

    @property
    def text(self) -> str:
        return self.content.decode("utf-8")


class _ASGIStreamResponse:
    def __init__(
        self,
        status_code: int,
        headers: _CaseInsensitiveHeaders,
        out_queue: queue.Queue[tuple[str, Any]],
        disconnect: Any,
        thread: threading.Thread,
        timeout: float = 5.0,
    ) -> None:
        self.status_code = status_code
        self.headers = headers
        self._out_queue = out_queue
        self._disconnect = disconnect
        self._thread = thread
        self._timeout = timeout
        self._closed = False

    def iter_bytes(self) -> Iterator[bytes]:
        while True:
            kind, payload = self._out_queue.get(timeout=self._timeout)
            if kind == "body":
                chunk, more_body = payload
                if chunk:
                    yield chunk
                if not more_body:
                    break
            elif kind == "done":
                break
            elif kind == "error":
                raise payload

    def iter_lines(self) -> Iterator[str]:
        decoder = codecs.getincrementaldecoder("utf-8")()
        buf = ""
        for chunk in self.iter_bytes():
            buf += decoder.decode(chunk)
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                yield line[:-1] if line.endswith("\r") else line
        buf += decoder.decode(b"", final=True)
        if buf:
            yield buf[:-1] if buf.endswith("\r") else buf

    def read(self) -> bytes:
        return b"".join(self.iter_bytes())

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._disconnect()
        self._thread.join(timeout=self._timeout)


class _ASGIClient:
    """Minimal in-process ASGI TestClient fallback when starlette's httpx/httpx2
    dependency is not installed in the test virtualenv."""

    __test__ = False

    def __init__(self, app: Any) -> None:
        self.app = app

    @contextmanager
    def stream(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Iterator[_ASGIStreamResponse]:
        split = urlsplit(url)
        query_parts = [split.query] if split.query else []
        if params:
            query_parts.append(urlencode(params, doseq=True))
        query_string = "&".join(query_parts)

        req_headers = [(k.lower().encode("latin-1"), str(v).encode("latin-1")) for k, v in (headers or {}).items()]
        if not any(k == b"host" for k, _ in req_headers):
            req_headers.append((b"host", b"testserver"))

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": split.path or "/",
            "raw_path": (split.path or "/").encode("ascii"),
            "query_string": query_string.encode("ascii"),
            "root_path": "",
            "headers": req_headers,
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }

        out_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        loop_ready = threading.Event()
        state: dict[str, Any] = {"loop": None, "recv_queue": None, "disconnected": False}

        def runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            recv_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            recv_queue.put_nowait({"type": "http.request", "body": b"", "more_body": False})
            state["loop"] = loop
            state["recv_queue"] = recv_queue
            loop_ready.set()

            async def receive() -> dict[str, Any]:
                if state["disconnected"] and recv_queue.empty():
                    return {"type": "http.disconnect"}
                msg = await recv_queue.get()
                if msg.get("type") == "http.disconnect":
                    state["disconnected"] = True
                return msg

            async def send(message: dict[str, Any]) -> None:
                mtype = message["type"]
                if mtype == "http.response.start":
                    out_queue.put(("start", (message["status"], message.get("headers", []))))
                elif mtype == "http.response.body":
                    out_queue.put(("body", (message.get("body", b""), bool(message.get("more_body", False)))))

            try:
                loop.run_until_complete(self.app(scope, receive, send))
                out_queue.put(("done", None))
            except BaseException as exc:  # noqa: BLE001
                out_queue.put(("error", exc))
            finally:
                loop.close()

        thread = threading.Thread(target=runner, daemon=True)
        thread.start()
        loop_ready.wait(timeout=5.0)

        def disconnect() -> None:
            state["disconnected"] = True
            loop = state.get("loop")
            rq = state.get("recv_queue")
            if loop is not None and rq is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(rq.put_nowait, {"type": "http.disconnect"})
                except RuntimeError:
                    pass

        kind, payload = out_queue.get(timeout=5.0)
        if kind == "error":
            thread.join(timeout=5.0)
            raise payload
        assert kind == "start", f"unexpected ASGI message before response start: {kind}"
        status, raw_headers = payload
        resp = _ASGIStreamResponse(
            status_code=status,
            headers=_CaseInsensitiveHeaders(raw_headers),
            out_queue=out_queue,
            disconnect=disconnect,
            thread=thread,
        )
        try:
            yield resp
        finally:
            resp.close()

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> _BufferedResponse:
        with self.stream("GET", url, params=params, headers=headers) as resp:
            return _BufferedResponse(resp.status_code, resp.headers, resp.read())


TestClient = _FastAPITestClient if _FastAPITestClient is not None else _ASGIClient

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
