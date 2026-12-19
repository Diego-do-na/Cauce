"""Translate agent output into the local Cauce event journal."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

from core import events

AUTO_DIR = Path(__file__).resolve().parents[1] / "logs" / "auto"
_SESSION = re.compile(r"(.+)-(codex|opencode)-([0-9]+)\.log")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def _record(value):
    return value if isinstance(value, dict) else {}


def _decode(line: str) -> dict:
    try:
        return _record(json.loads(line))
    except (ValueError, RecursionError):
        return {}


def _send(task_id, agent, kind, **fields):
    data = {"agent": agent}
    for key, value in fields.items():
        if isinstance(value, str) and value.strip():
            data[key] = value.strip()[:1000].encode("utf-8", "replace").decode()
    if kind == "message" and "text" not in data:
        return
    if kind == "tool" and "name" not in data:
        return
    events.emit(task_id, kind, data)


def post_tool_use(task_id: str, payload: dict) -> None:
    """Only journal tool metadata. Arguments and responses can contain secrets."""
    if payload.get("hook_event_name") == "PostToolUse":
        _send(task_id, "claude", "tool", name=payload.get("tool_name"),
              tool_use_id=payload.get("tool_use_id"), session_id=payload.get("session_id"))


def claude_stream(task_id: str, lines: Iterable[str]) -> None:
    """Consume complete stream-json messages, ignoring partial deltas and echoes."""
    for line in lines:
        obj = _decode(line)
        kind = obj.get("type")
        session = obj.get("session_id")
        if kind == "system" and obj.get("subtype") == "init":
            _send(task_id, "claude", "session_start", session_id=session, model=obj.get("model"))
        elif kind == "assistant":
            blocks = _record(obj.get("message")).get("content")
            if not isinstance(blocks, list):
                continue
            for block in blocks:
                part = _record(block)
                if part.get("type") == "text":
                    _send(task_id, "claude", "message", text=part.get("text"), session_id=session)
                elif part.get("type") == "tool_use":
                    _send(task_id, "claude", "tool", name=part.get("name"),
                          tool_use_id=part.get("id"), session_id=session)
        elif kind == "result":
            failed = obj.get("is_error") or obj.get("subtype", "success") != "success"
            _send(task_id, "claude", "error" if failed else "finish",
                  status=obj.get("subtype"), session_id=session,
                  text=obj.get("result") if failed else None)
        elif kind == "error":
            _send(task_id, "claude", "error", text=_record(obj.get("error")).get("message"))


def _structured(task_id, agent, obj):
    kind = obj.get("type")
    if kind in ("error", "turn.failed"):
        error = _record(obj.get("error"))
        _send(task_id, agent, "error", text=error.get("message") or
              _record(error.get("data")).get("message") or obj.get("message"))
    elif agent == "codex":
        if kind == "item.completed":
            item = _record(obj.get("item"))
            name = item.get("type")
            if name == "agent_message":
                _send(task_id, agent, "message", text=item.get("text"))
            elif name in ("command_execution", "file_change", "mcp_tool_call", "web_search"):
                _send(task_id, agent, "tool", name=item.get("tool") or name,
                      status=item.get("status"), tool_use_id=item.get("id"))
        elif kind == "turn.completed":
            _send(task_id, agent, "finish")
    else:
        part = _record(obj.get("part"))
        if kind == "text":
            _send(task_id, agent, "message", text=part.get("text"))
        elif kind == "tool_use":
            _send(task_id, agent, "tool", name=part.get("tool"),
                  status=_record(part.get("state")).get("status"), tool_use_id=part.get("callID"))
        elif kind == "step_finish" and part.get("reason") == "stop":
            _send(task_id, agent, "finish")


def auto_stream(filename: str, lines: Iterable[str]) -> None:
    """Read one auto_loop session, including its command header if present."""
    match = _SESSION.fullmatch(Path(filename).name)
    if not match:
        raise ValueError("expected <task>-<codex|opencode>-<attempt>.log")
    task_id, agent, attempt = match.groups()
    _send(task_id, agent, "session_start", attempt=attempt)
    section = ""
    for raw in lines:
        line = _ANSI.sub("", raw).strip()
        if not line or line.startswith(("$ codex exec ", "$ opencode run ")):
            continue
        if line == "=== finish_task.py ===":
            break
        if line.startswith("{"):
            _structured(task_id, agent, _decode(line))
            continue
        if re.match(r"(?i)^error\b", line):
            _send(task_id, agent, "error", text=line)
        elif agent == "codex":
            # The user section repeats the entire prompt. Exec includes command output.
            if line in ("user", "thinking", "codex", "exec", "file update", "tokens used"):
                section = line
                if line in ("exec", "file update"):
                    _send(task_id, agent, "tool", name=line)
                elif line == "tokens used":
                    _send(task_id, agent, "finish")
            elif line.startswith("tool "):
                section = "tool"
                _send(task_id, agent, "tool", name=line[5:].split("(")[0])
            elif section == "codex":
                _send(task_id, agent, "message", text=line)
        elif line.startswith((">", "· ", "∙ ")):
            continue
        elif line.startswith(("|", "┃", "│", "→", "←", "$ ", "✱", "⚙")):
            label = line[1:].strip()
            if label:
                _send(task_id, agent, "tool", name="Bash" if line.startswith("$") else label.split()[0])
        else:
            _send(task_id, agent, "message", text=line)


def import_log(path: Path) -> None:
    with Path(path).open(encoding="utf-8", errors="replace") as lines:
        auto_stream(Path(path).name, lines)
