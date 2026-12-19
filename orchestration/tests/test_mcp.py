"""C06: Cauce MCP server (core.mcp). Tools are called directly with a fake
backend (no git, no network); the FastMCP wiring tests skip without `mcp`."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ORCH = Path(__file__).resolve().parents[1]
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

from core import events as events_mod  # noqa: E402
from core.contract import validate_next_task  # noqa: E402
from core.mcp import backend, get, list_tools, tool, unregister  # noqa: E402
from core.mcp.backend import Backend  # noqa: E402
from core.mcp.server import main as server_main  # noqa: E402
from core.mcp.tools.finish import handoff_text  # noqa: E402
from core.store import Store  # noqa: E402

TOOLS = {"next_task", "finish", "report", "events", "board", "remember"}
OWNER = "diego-claude"


def task(tid, status="todo", deps=(), **kw):
    t = {"id": tid, "title": f"title {tid}", "description": f"do {tid}", "scope": [f"src/{tid}/"],
         "depends_on": list(deps), "test_paths": [], "suggested_model": "sonnet",
         "status": status, "owner": None, "branch": None, "claimed_at": None, "done_at": None}
    t.update(kw)
    return t


def claimed(tid, owner=OWNER, **kw):
    return task(tid, "claimed", owner=owner, branch=f"task/{tid}",
                claimed_at="2026-12-18T05:00:00+00:00", **kw)


def board_data(*tasks_):
    return {"tasks": list(tasks_) or [task("A", "done", done_at="2026-12-18T00:00:00+00:00"),
                                      claimed("B", deps=["A"]), task("C", deps=["A"]), task("D", deps=["C"])],
            "memory": [{"id": "M001", "text": "Project wide lesson", "paths": [], "kinds": [],
                        "source": "X", "at": ""}]}


class Fake:
    """Stands in for the scripts: records calls, optionally edits tasks.yaml."""

    def __init__(self, tasks_file, effects=None, codes=None):
        self.tasks_file, self.effects, self.codes, self.calls = tasks_file, effects or {}, codes or {}, []

    def __call__(self, name, args):
        self.calls.append((name, list(args)))
        key = name if name in self.effects or name in self.codes else (name, args[0])
        effect = self.effects.get(key)
        if effect:
            data = yaml.safe_load(self.tasks_file.read_text())
            effect(data, args)
            self.tasks_file.write_text(yaml.safe_dump(data, sort_keys=False))
        code = self.codes.get(key, 0)
        return subprocess.CompletedProcess([name], code, f"{name} out", "error: refused" if code else "")


def by_id(data, tid):
    return next(t for t in data["tasks"] if t["id"] == tid)


@pytest.fixture(autouse=True)
def events_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(events_mod, "EVENTS_DIR", tmp_path / "events")
    return tmp_path / "events"


@pytest.fixture
def env(tmp_path):
    tasks_file = tmp_path / "tasks.yaml"
    tasks_file.write_text(yaml.safe_dump(board_data(), sort_keys=False))
    st = Store.open(tmp_path / "state.db", tasks_file=tasks_file)
    wt = tmp_path / "task-B"
    wt.mkdir()
    worktrees = {"task/B": str(wt)}

    def make(effects=None, codes=None, owner=OWNER):
        fake = Fake(tasks_file, effects, codes)
        be = Backend(store=st, root=tmp_path, runner=fake, owner=owner, worktrees=lambda: worktrees)
        backend.use(be)
        return fake
    make.tasks_file, make.worktree, make.store, make.worktrees = tasks_file, wt, st, worktrees
    yield make
    backend.use(None)
    st.close()


def call(name, **kw):
    return get(name).fn(**kw)


def finish_result(tid="B", status="done", **kw):
    r = {"schema_version": "1.0", "task_id": tid, "status": status, "summary": "did the thing",
         "files_changed": ["src/B/b.py"], "tests": {"ran": True, "passed": True},
         "lessons": ["Use X not Y."], "subtasks_proposed": [],
         "usage": {"input_tokens": 0, "output_tokens": 0, "estimated": True}}
    r.update(kw)
    return r


# -- registry / server ------------------------------------------------------------

def test_all_tools_registered_with_descriptions():
    names = {t.name for t in list_tools()}
    assert TOOLS <= names
    for t in list_tools():
        assert t.description and callable(t.fn)
    order = [t.name for t in list_tools()]
    assert order.index("next_task") < order.index("finish")


def test_registering_a_tool_needs_no_server_change():
    @tool("zz_probe", order=999)
    def probe(x: int) -> dict:
        """Probe tool."""
        return {"x": x}
    try:
        assert get("zz_probe").description == "Probe tool."
        assert list_tools()[-1].name == "zz_probe"
    finally:
        unregister("zz_probe")
    assert "zz_probe" not in {t.name for t in list_tools()}


def test_list_flag_works_without_mcp(capsys):
    assert server_main(["--list"]) == 0
    out = capsys.readouterr().out
    assert all(f"{n}:" in out for n in TOOLS)


def test_build_server_registers_every_tool():
    pytest.importorskip("mcp")
    import anyio
    from core.mcp.server import build_server
    server = build_server()
    listed = anyio.run(server.list_tools)
    assert TOOLS <= {t.name for t in listed}
    nt = next(t for t in listed if t.name == "next_task")
    assert {"agent", "owner", "task_id"} <= set(nt.inputSchema["properties"])


def test_stdio_server_lists_tools(tmp_path):
    pytest.importorskip("mcp")
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "core.mcp"], cwd=str(ORCH),
                                       env={**os.environ, "CAUCE_STATE_DB": str(tmp_path / "s.db")})
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return {t.name for t in (await s.list_tools()).tools}
    assert TOOLS <= anyio.run(go)


# -- next_task ----------------------------------------------------------------------

def test_next_task_resumes_own_claim_without_claiming(env):
    fake = env()
    p = call("next_task", agent="claude")
    assert validate_next_task(p) == []
    assert p["task"]["id"] == "B" and p["claim"]["owner"] == OWNER
    assert p["claim"]["worktree"] == str(env.worktree) and p["claim"]["branch"] == "task/B"
    assert fake.calls == []
    evs, _ = events_mod.read("B")
    assert evs[-1]["type"] == "session_start" and evs[-1]["data"]["resumed"] is True


def test_next_task_claims_through_claim_script(env):
    def claim(data, args):
        t = by_id(data, "C")
        t.update(status="claimed", owner=args[1], branch="task/C", claimed_at="2026-12-18T06:00:00+00:00")
    fake = env(effects={"claim_task": claim}, owner="diego")
    p = call("next_task", agent="codex")
    assert fake.calls == [("claim_task", ["--owner", "diego-codex"])]
    assert p["task"]["id"] == "C" and p["claim"]["owner"] == "diego-codex"
    assert validate_next_task(p) == []
    assert events_mod.read("C")[0][-1]["data"]["resumed"] is False


def test_next_task_nothing_eligible_is_not_an_error(env):
    env(codes={"claim_task": 1}, owner="someone-else")
    out = call("next_task")
    assert out["task"] is None and "refused" in out["reason"]


def test_next_task_by_id(env):
    env(owner="nobody")
    assert call("next_task", task_id="B")["task"]["id"] == "B"
    with pytest.raises(ValueError, match="only claimed"):
        call("next_task", task_id="C")
    with pytest.raises(ValueError, match="unknown"):
        call("next_task", task_id="ZZ")


def test_owner_resolution(monkeypatch):
    monkeypatch.setenv("CAUCE_OWNER", "ana")
    be = Backend(root=".", runner=lambda *a: None)
    assert be.owner() == "ana"
    assert be.owner(agent="codex") == "ana-codex"
    assert be.owner("x", agent="codex") == "x"
    monkeypatch.setenv("CAUCE_OWNER", "ana-codex")
    assert be.owner(agent="codex") == "ana-codex"


# -- finish -------------------------------------------------------------------------

def test_finish_rejects_invalid_result(env):
    fake = env()
    out = call("finish", result={"task_id": "B", "status": "done"})
    assert out["ok"] is False and out["errors"]
    assert fake.calls == []


def test_finish_rejects_unclaimed_task(env):
    env()
    out = call("finish", result=finish_result("C"))
    assert out["ok"] is False and "expected 'claimed'" in out["errors"][0]


def test_finish_done_writes_handoff_and_runs_finish_script(env):
    def done(data, args):
        by_id(data, "B").update(status="done", done_at="2026-12-18T07:00:00+00:00")
    fake = env(effects={"finish_task": done})
    out = call("finish", result=finish_result())
    assert out["ok"] is True and out["board_status"] == "done"
    assert fake.calls == [("finish_task", ["--task-id", "B"])]
    text = (env.worktree / ".cauce-handoff.md").read_text()
    assert "did the thing" in text and "## Lessons" in text and "Use X not Y." in text
    assert [e["type"] for e in events_mod.read("B")[0]] == ["finish"]


def test_finish_done_refused_keeps_task_claimed(env):
    env(codes={"finish_task": 1})
    out = call("finish", result=finish_result())
    assert out["ok"] is False and out["board_status"] == "claimed" and "refused" in out["output"]
    assert [e["type"] for e in events_mod.read("B")[0]] == ["finish", "error"]


def test_finish_failed_escalates(env):
    fake = env()
    out = call("finish", result=finish_result(status="failed", tests={"ran": True, "passed": False}))
    assert out["ok"] is True
    assert fake.calls[0][0] == "task_event" and fake.calls[0][1][:2] == ["escalate", "B"]


def test_finish_blocked_notes_then_releases(env):
    def release(data, args):
        by_id(data, "B").update(status="todo", owner=None)
    fake = env(effects={("task_event", "release"): release})
    out = call("finish", result=finish_result(status="blocked", tests={"ran": False, "passed": None}))
    assert [c[1][0] for c in fake.calls] == ["note", "release"]
    assert out["ok"] is True and out["board_status"] == "todo"


def test_finish_needs_split_records_proposals_only(env):
    fake = env()
    subs = [{"title": "Split part", "scope": ["src/B/x/"], "description": "why"}]
    out = call("finish", result=finish_result(status="needs_split", subtasks_proposed=subs))
    assert out["ok"] is True and out["board_status"] == "claimed"
    assert len(fake.calls) == 1 and fake.calls[0][1][0] == "note"
    assert "Split part (scope: src/B/x/): why" in fake.calls[0][1][2]


def test_handoff_text_appends_to_agent_file_and_feeds_memory():
    from memory import extract_lessons
    existing = "# B\n\nbuilt it\n\n## Lessons\n- Old lesson.\n"
    text = handoff_text(finish_result(lessons=["Old lesson.", "New lesson."]), existing)
    assert text.startswith(existing.rstrip())
    assert text.count("Old lesson.") == 1
    assert extract_lessons(text) == ["Old lesson.", "New lesson."]
    fresh = handoff_text(finish_result())
    assert extract_lessons(fresh) == ["Use X not Y."] and "src/B/b.py" in fresh


# -- report / events / board / remember ------------------------------------------------

def test_report_and_events_roundtrip():
    c1 = call("report", task_id="B", message="running tests", type="test", data={"passed": True})["cursor"]
    call("report", task_id="B", message="hi")
    out = call("events", task_id="B")
    assert [e["type"] for e in out["events"]] == ["test", "message"]
    assert out["events"][0]["data"] == {"message": "running tests", "passed": True}
    tail = call("events", task_id="B", since=c1)
    assert [e["data"]["message"] for e in tail["events"]] == ["hi"] and tail["cursor"] == out["cursor"]
    capped = call("events", task_id="B", limit=1)
    assert len(capped["events"]) == 1 and capped["skipped"] == 1
    with pytest.raises(ValueError):
        call("report", task_id="B", message="x", type="finish")


def test_board(env):
    env()
    out = call("board")
    assert out["counts"] == {"done": 1, "claimed": 1, "todo": 2}
    assert out["eligible"] == ["C"]
    assert [t["id"] for t in call("board", status="todo")["tasks"]] == ["C", "D"]


def test_remember_goes_through_memory_script(env):
    fake = env()
    out = call("remember", text="  Use   the lock. ", paths=["src/"], kinds=["backend"])
    assert out["ok"] is True
    assert fake.calls == [("memory", ["remember", "Use the lock.", "--path", "src/", "--kind", "backend"])]
    with pytest.raises(ValueError):
        call("remember", text="  ")


# -- backend plumbing ------------------------------------------------------------------

def test_run_script_runs_from_root(tmp_path):
    scripts = tmp_path / "orchestration" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "hello.py").write_text("import os, sys\nprint(os.getcwd(), sys.argv[1:])\n")
    proc = Backend(root=tmp_path).run_script("hello", ["--x", "1"])
    assert proc.returncode == 0
    assert str(tmp_path.resolve()) in proc.stdout and "['--x', '1']" in proc.stdout


def test_git_worktrees_maps_task_branches(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "init"], cwd=root, check=True)
    subprocess.run(["git", "worktree", "add", "-q", str(tmp_path / "task-Z"), "-b", "task/Z"],
                   cwd=root, check=True)
    be = Backend(root=root)
    assert Path(be.worktree("Z")).resolve() == (tmp_path / "task-Z").resolve()
    assert be.worktree("nope") is None
