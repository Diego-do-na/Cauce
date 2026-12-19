"""C07: JSON command line, without touching a shared claim or running a merge."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ORCH = Path(__file__).resolve().parents[1]
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

from core import cli
from core.contract import EXAMPLES_DIR, validate_next_task


def run_cli(tmp_path, *args, stdin=""):
    env = dict(os.environ, CAUCE_NO_DOTENV="1", CAUCE_TARGET_REPO="",
               CAUCE_STATE_DB=str(tmp_path / "state.db"))
    proc = subprocess.run([sys.executable, "-m", "core.cli", *args, "--json"],
                          input=stdin, text=True, capture_output=True, cwd=ORCH, env=env)
    assert len(proc.stdout.splitlines()) == 1, proc
    return proc.returncode, json.loads(proc.stdout)


def test_board(tmp_path):
    code, result = run_cli(tmp_path, "board")
    assert code == 0, result
    assert "counts" in result


@pytest.mark.parametrize("raw", ["{", "null", '{"task_id":"T1"}'])
def test_bad_finish(tmp_path, raw):
    code, result = run_cli(tmp_path, "finish", stdin=raw)
    assert code == 2
    assert result["error"]
    assert not (tmp_path / "state.db").exists()


def test_unknown_argument(tmp_path):
    code, result = run_cli(tmp_path, "next", "--unknown")
    assert code == 2
    assert "--unknown" in result["error"]


@pytest.mark.parametrize("status", ["done", "failed", "blocked", "needs_split"])
def test_finish(monkeypatch, capsys, status):
    path = EXAMPLES_DIR / "finish" / "valid" / f"{status}.json"
    raw = path.read_text(encoding="utf-8")
    calls = []

    def finish(result):
        print("diagnostic")
        calls.append(result)
        return {"ok": True, "status": result["status"]}

    monkeypatch.setattr(cli, "tool", lambda name: {"finish": finish}[name])
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    args = [] if status == "done" else ["--input", str(path)]
    assert cli.main(["finish", "--json", *args]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"ok": True, "status": status}
    assert "diagnostic" in captured.err
    assert calls == [json.loads(raw)]


def test_next(monkeypatch, capsys):
    from core.payload import build_task_payload

    def next_task(owner, agent, task_id):
        assert (owner, agent, task_id) == ("diego", "codex", "C07")
        return build_task_payload({"id": task_id, "owner": owner, "agent": agent,
                                   "scope": ["src/"], "description": "Prueba de integración"})

    monkeypatch.setattr(cli, "tool", lambda name: {"next_task": next_task}[name])
    assert cli.main(["next", "--json", "--owner", "diego", "--agent", "codex",
                     "--task-id", "C07"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert not validate_next_task(payload)
    assert payload["task"]["id"] == "C07"
    assert list(payload)[0] == "schema_version"


@pytest.fixture
def local(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from core.cli import standalone
    from core.store import Store

    db = tmp_path / "local.db"
    with Store(db) as store:
        store.sync_from_data({"tasks": [{"id": "T014", "status": "claimed",
                                        "owner": "ana", "agent": "codex", "scope": ["src/"]}]})
    monkeypatch.setattr(standalone, "Store", SimpleNamespace(open=lambda: Store(db)))
    claims = SimpleNamespace(task_worktree_path=lambda tid: tmp_path / tid)
    monkeypatch.setattr(standalone, "script", lambda name: claims)
    monkeypatch.setattr(cli, "tool", lambda name: getattr(standalone, name))
    return standalone


def test_resume_without_claim(local, monkeypatch, capsys):
    monkeypatch.setattr(local, "_run", lambda *args: pytest.fail("unexpected claim"))
    assert cli.main(["next", "--owner", "ana", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert not validate_next_task(payload)
    assert payload["claim"]["owner"] == "ana"


def test_no_task(local, monkeypatch, capsys):
    monkeypatch.setattr(local, "_run", lambda *args: (1, "nothing eligible"))
    assert cli.main(["next", "--owner", "other", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["task"] is None


@pytest.mark.parametrize("status,expected", [
    ("done", ["--task-id"]), ("failed", ["escalate"]),
    ("blocked", ["note", "release"]), ("needs_split", ["note"]),
])
def test_local_finish(local, monkeypatch, capsys, status, expected):
    calls = []
    path = EXAMPLES_DIR / "finish" / "valid" / f"{status}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["task_id"] = "T014"
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))

    def run(name, *args):
        calls.append(args[0])
        return (1, "refused") if name == "finish_task" else (0, "ok")

    monkeypatch.setattr(local, "_run", run)
    assert cli.main(["finish", "--json"]) == int(status == "done")
    assert json.loads(capsys.readouterr().out)["ok"] == (status != "done")
    assert calls == expected


def test_nonfinite_usage_rejected(tmp_path):
    path = EXAMPLES_DIR / "finish" / "valid" / "done.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["usage"]["cost_usd"] = float("nan")
    code, result = run_cli(tmp_path, "finish", stdin=json.dumps(data))
    assert code == 2
    assert result["error"]
    assert not (tmp_path / "state.db").exists()
