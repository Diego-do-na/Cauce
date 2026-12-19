"""C11: two independent stdio sessions sharing only on-disk project state."""
import asyncio
from contextlib import asynccontextmanager
from importlib.util import find_spec
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml

ORCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ORCH))
from core.contract import validate_next_task
from core.graph_index import GraphIndex
from core.store import Store

LESSON = "Keep prices in cents."


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()


def open_store(state):
    return Store.open(state / "state.db", tasks_file=state / "board.yaml")


@pytest.fixture
def project(tmp_path, monkeypatch):
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "main"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "fixture@example.org")
    git(root, "config", "commit.gpgsign", "false")
    (root / "prices.py").write_text("def old_price(): return 12\n")
    (root / "stable.py").write_text("def currency(): return 'USD'\n")
    resources = root / "library/checklists"
    resources.mkdir(parents=True)
    shutil.copy(ORCH.parent / "library/validate.py", resources.parent)
    (resources / "L001-prices.md").write_text("""---
id: L001
kind: checklist
stack: [python]
tags: [currency]
source_project: Shop
approved_by: Diego
created: "2026-12-18"
---
# Prices

Check rounding.
""")
    git(root, "add", ".")
    git(root, "commit", "-qm", "initial")
    git(root, "worktree", "add", "-qb", "task/T1", tmp_path / "work")
    task = {"id": "T1", "title": "Rename price", "description": "Rename old_price",
            "scope": ["prices.py"], "depends_on": [], "test_paths": [],
            "suggested_model": "sonnet", "status": "todo"}
    (tmp_path / "board.yaml").write_text(yaml.safe_dump({"tasks": [task]}))
    with open_store(tmp_path) as store:
        GraphIndex(store, root).reindex()
    return tmp_path


@asynccontextmanager
async def client(state):
    args = [str(Path(__file__).with_name("stdio_server.py")), str(state)]
    if find_spec("mcp") is None:
        # Minimal environments still exercise every tool and process restart.
        # Only the SDK handshake and wire format require the mcp dependency.
        with subprocess.Popen([sys.executable, *args, "--registry"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
            async def invoke(name, **kwargs):
                print(json.dumps([name, kwargs]), file=proc.stdin, flush=True)
                line = proc.stdout.readline()
                assert line, f"Registry process exited during {name}"
                return json.loads(line)

            yield invoke
            proc.stdin.close()
            assert proc.wait(timeout=10) == 0
        return

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=sys.executable, args=args)
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name, **args):
            response = await session.call_tool(name, args)
            assert not response.isError, response.content
            return json.loads(response.content[0].text)

        yield call


def test_mcp_lifecycle(project):
    asyncio.run(lifecycle(project))


async def lifecycle(state):
    root = state / "main"
    async with client(state) as call:
        assert (await call("board"))["eligible"] == ["T1"]
        payload = await call("next_task", owner="tester", agent="codex")
        assert validate_next_task(payload) == []
        assert payload["task"]["id"] == "T1"
        work = Path(payload["claim"]["worktree"])
        assert work.samefile(state / "work")
        graph = payload["context"]["graph"]
        assert graph["index_commit"] == git(root, "rev-parse", "HEAD")
        assert "def old_price" in graph["slice"]
        resource, = payload["library"]
        assert resource["id"] == "L001" and "Check rounding." in resource["body"]
        assert (await call("library", task_id="T1"))["items"] == [resource]

        for text in (LESSON, " KEEP  prices in cents. "):
            assert (await call("remember", text=text))["ok"]
        report = await call("report", task_id="T1", message="Renaming price")
        live = await call("events", task_id="T1")
        assert [e["type"] for e in live["events"]] == ["session_start", "message"]
        assert live["events"][1]["data"]["message"] == "Renaming price"
        assert live["cursor"] == report["cursor"]

        (work / "prices.py").write_text("def new_price(): return 12\n")
        git(work, "commit", "-qam", "Rename price")
        result = {"schema_version": "1.0", "task_id": "T1", "status": "done",
                  "summary": "Renamed old_price", "files_changed": ["prices.py"],
                  "tests": {"ran": False, "passed": None}, "lessons": [LESSON],
                  "subtasks_proposed": [], "usage": {"input_tokens": 0,
                  "output_tokens": 0, "estimated": True}}
        done = await call("finish", result=result)
        assert done["ok"] and done["board_status"] == "done", done
        assert LESSON in (work / ".cauce-handoff.md").read_text()
        head = git(root, "rev-parse", "main")
        assert head == git(work, "rev-parse", "HEAD")
        assert head != graph["index_commit"]

        # finish does not yet invoke the incremental indexer.
        with open_store(state) as store:
            assert GraphIndex(store, root).reindex(changed=True) == ["prices.py"]
        assert (await call("locate", query="new_price"))["total"] == 1

    async with client(state) as call:
        task, = (await call("board"))["tasks"]
        assert (task["id"], task["status"]) == ("T1", "done")
        log = await call("events", task_id="T1")
        assert log["events"][:2] == live["events"]
        tail = await call("events", task_id="T1", since=report["cursor"])
        event, = tail["events"]
        assert event["type"] == "finish" and event["data"] == result
        assert (await call("locate", query="old_price"))["total"] == 0
        updated = await call("locate", query="new_price")
        assert updated["index_commit"] == head
        match, = updated["matches"]
        assert match["path"] == "prices.py"
        assert "def new_price" in (await call("slice", scope=["prices.py"]))["slice"]
        assert (await call("library", task_id="T1"))["items"] == [resource]
    with open_store(state) as store:
        assert [m["text"] for m in store.list_memory()] == [LESSON]


def test_invalid_finish_preserves_claim_and_memory(project):
    async def resume():
        async with client(project) as call:
            initial = await call("next_task", owner="tester", agent="codex")
            assert initial["project_memory"] == []
            assert (await call("remember", text=LESSON))["ok"]
            refused = await call("finish", result={"task_id": "T1", "status": "done"})
            assert not refused["ok"] and refused["errors"]
            assert not (project / "work/.cauce-handoff.md").exists()

        async with client(project) as call:
            assert (await call("board", status="claimed"))["tasks"][0]["id"] == "T1"
            resumed = await call("next_task", owner="tester", agent="codex")
            assert validate_next_task(resumed) == []
            assert resumed["claim"] == initial["claim"]
            assert resumed["project_memory"] == [LESSON]
            log = await call("events", task_id="T1")
            assert [e["type"] for e in log["events"]] == ["session_start", "session_start"]
            assert [e["data"]["resumed"] for e in log["events"]] == [False, True]

    asyncio.run(resume())
