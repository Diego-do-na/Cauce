import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import events
from integrations import auto_stream, claude_stream, import_log
from integrations import __main__ as cli


@pytest.fixture(autouse=True)
def journal(tmp_path, monkeypatch):
    monkeypatch.setattr(events, "EVENTS_DIR", tmp_path / "events")


def records(task="T-01"):
    return events.read(task)[0]


def kinds():
    return [event["type"] for event in records()]


def test_hook(monkeypatch, capsys):
    from io import StringIO

    monkeypatch.setenv("CAUCE_TASK_ID", "T-01")
    monkeypatch.setattr(sys, "argv", ["integrations", "hook"])
    payload = dict(hook_event_name="PostToolUse", tool_name="Read", session_id="abc",
                   tool_use_id="xyz", tool_input={"password": "secret"}, tool_response="secret")
    for raw in (json.dumps(payload), json.dumps(dict(payload, hook_event_name="PreToolUse")),
                "bad json", "[]"):
        monkeypatch.setattr(sys, "stdin", StringIO(raw))
        assert cli.main() == 0
    assert capsys.readouterr().out == ""
    assert kinds() == ["tool"]
    assert records()[0]["data"] == dict(agent="claude", name="Read", session_id="abc",
                                        tool_use_id="xyz")


def test_stream_json():
    def stream():
        yield '{"type":"system","subtype":"init","session_id":"abc"}'
        assert kinds() == ["session_start"]
        yield "diagnostic"
        yield '{"type":"user","message":{"content":"secret"}}'
        yield '{"type":"assistant","message":{"content":null}}'
        yield json.dumps(dict(type="assistant", message=dict(content=[
            None, dict(type="thinking", text="secret"), dict(type="text", text="sí"),
            dict(type="tool_use", id="xyz", name="Edit", input="secret")])))
        yield '{"type":"result","subtype":"success","result":"sí"}'

    claude_stream("T-01", stream())
    assert kinds() == ["session_start", "message", "tool", "finish"]
    assert records()[1]["data"]["text"] == "sí"
    assert "secret" not in str(records())


def test_claude_error():
    claude_stream("T-01", ['{"type":"result","is_error":true,"result":"timeout"}'])
    assert kinds() == ["error"]
    assert records()[0]["data"]["text"] == "timeout"


@pytest.mark.parametrize("agent,body,expected", [
    ("codex", "OpenAI Codex\nuser\nsecret\nthinking\nsecret\nexec\nsecret\ncodex\nListo\n"
              "tokens used\n12\nListo", ["tool", "message", "finish"]),
    ("opencode", "> build · local\n\x1b[32m| Read\x1b[0m secret\n$ echo secret\nListo\n"
                 "Error: timeout", ["tool", "tool", "message", "error"]),
])
def test_auto_loop_file(tmp_path, monkeypatch, agent, body, expected):
    path = tmp_path / f"T-01-{agent}-2.log"
    command = "codex exec" if agent == "codex" else "opencode run"
    path.write_text(f"$ {command} secret\n\n{body}\n\n=== finish_task.py ===\nError: secret")
    monkeypatch.setattr(cli, "AUTO_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["integrations", "log", path.name])
    assert cli.main() == 0
    assert kinds() == ["session_start", *expected]
    assert records()[0]["data"] == {"agent": agent, "attempt": "2"}
    assert "secret" not in str(records())


@pytest.mark.parametrize("agent,lines", [
    ("codex", [
        '{"type":"thread.started"}',
        '{"type":"item.started","item":{"type":"command_execution"}}',
        '{"type":"item.completed","item":{"type":"command_execution","command":"secret"}}',
        '{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}',
        '{"type":"turn.completed"}']),
    ("opencode", [
        '{"type":"step_start"}',
        '{"type":"tool_use","part":{"tool":"bash","state":{"input":"secret"}}}',
        '{"type":"step_finish","part":{"reason":"tool-calls"}}',
        '{"type":"text","part":{"text":"ok"}}',
        '{"type":"step_finish","part":{"reason":"stop"}}']),
])
def test_json_logs(agent, lines):
    auto_stream(f"T-01-{agent}-1.log", ["{broken", *lines])
    assert kinds() == ["session_start", "tool", "message", "finish"]
    assert "secret" not in str(records())


def test_aggregate_log_rejected(tmp_path):
    path = tmp_path / "codex.log"
    path.touch()
    with pytest.raises(ValueError):
        import_log(path)
    assert not events.EVENTS_DIR.exists()


def test_pipe_uses_session_name_without_opening_file(monkeypatch):
    from io import StringIO

    monkeypatch.setattr(sys, "argv", ["integrations", "log", "T-01-codex-3.log", "--stdin"])
    monkeypatch.setattr(sys, "stdin", StringIO('{"type":"turn.failed","error":{"message":"offline"}}\n'))
    assert cli.main() == 0
    assert kinds() == ["session_start", "error"]
    assert records()[1]["data"]["text"] == "offline"


def test_hook_invalid_task_is_nonblocking(monkeypatch, capsys):
    from io import StringIO

    monkeypatch.setattr(sys, "argv", ["integrations", "hook", "../invalid"])
    monkeypatch.setattr(sys, "stdin", StringIO('{"hook_event_name":"PostToolUse","tool_name":"Read"}'))
    assert cli.main() == 0
    assert "invalid task_id" in capsys.readouterr().err
    assert not events.EVENTS_DIR.exists()
