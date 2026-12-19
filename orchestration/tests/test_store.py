"""C03: local SQLite store (core.store)."""

import os
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml

ORCH = Path(__file__).resolve().parents[1]
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

from core.store import SCHEMA_VERSION, Store, default_db_path, main_checkout, migrate  # noqa: E402

TABLES = {"meta", "tasks", "events_index", "memory", "graph_files", "graph_nodes",
          "graph_edges", "summaries", "library_index"}


def task(tid, status="todo", deps=(), **kw):
    t = {"id": tid, "title": f"title {tid}", "description": "d", "scope": [f"src/{tid}/"],
         "depends_on": list(deps), "test_paths": [], "suggested_model": "sonnet",
         "status": status, "owner": None, "branch": None, "claimed_at": None, "done_at": None}
    t.update(kw)
    return t


def write_board(path, tasks, memory=None):
    data = {"tasks": tasks}
    if memory is not None:
        data["memory"] = memory
    # bump mtime explicitly so the stat-based freshness check can't miss a rewrite
    old = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    os.utime(path, ns=(old + 10**9, old + 10**9))


@pytest.fixture
def board(tmp_path):
    p = tmp_path / "tasks.yaml"
    write_board(p, [task("A", "done", done_at="2026-12-18T00:00:00+00:00"),
                    task("B", deps=["A"]), task("C", deps=["B"]), task("D", "in_progress", owner="x"),
                    task("E", deps=["ZZZ"])],
                memory=[{"id": "M001", "text": "use WAL", "paths": ["orchestration/core/"],
                         "kinds": [], "source": "T1", "at": "2026-12-18"}])
    return p


@pytest.fixture
def store(tmp_path, board):
    st = Store.open(tmp_path / "state" / "repo.db", tasks_file=board)
    yield st
    st.close()


def test_creates_db_in_wal_with_all_tables(store):
    assert store.path.exists()
    assert store.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    names = {r[0] for r in store.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names
    assert store.version == SCHEMA_VERSION
    assert store.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_migrations_idempotent_and_reject_newer(tmp_path):
    db = tmp_path / "x.db"
    Store(db).close()
    conn = sqlite3.connect(db)
    assert migrate(conn) == SCHEMA_VERSION  # nothing pending, no error
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    with pytest.raises(RuntimeError):
        migrate(conn)
    conn.close()


def test_rebuild_mirrors_tasks_yaml(store):
    tasks = store.list_tasks()
    assert [t["id"] for t in tasks] == ["A", "B", "C", "D", "E"]
    b = store.get_task("B")
    assert b["depends_on"] == ["A"] and b["scope"] == ["src/B/"] and b["description"] == "d"
    assert store.get_task("nope") is None
    assert [t["id"] for t in store.list_tasks("todo")] == ["B", "C", "E"]
    assert [t["id"] for t in store.list_tasks(["done", "in_progress"])] == ["A", "D"]
    assert store.status_counts() == {"done": 1, "todo": 3, "in_progress": 1}


def test_eligible_tasks_follow_dependencies(store):
    # C waits on B (todo), E depends on an unknown task
    assert [t["id"] for t in store.eligible_tasks()] == ["B"]


def test_unknown_fields_roundtrip(tmp_path):
    p = tmp_path / "tasks.yaml"
    write_board(p, [task("A", notes=["n1"], attempts=2, _route={"tier": 1})])
    with Store.open(tmp_path / "s.db", tasks_file=p) as st:
        t = st.get_task("A")
        assert t["notes"] == ["n1"] and t["attempts"] == 2 and t["_route"] == {"tier": 1}


def test_reads_refresh_when_yaml_changes(store, board):
    write_board(board, [task("A", "done"), task("B", "done", deps=["A"]), task("C", deps=["B"])])
    assert [t["id"] for t in store.eligible_tasks()] == ["C"]
    assert store.get_task("D") is None


def test_unchanged_yaml_is_not_rebuilt(store, board):
    assert store.sync_from_yaml() is False
    assert store.sync_from_yaml(force=True) is True


def test_persists_across_restart(tmp_path, board):
    db = tmp_path / "p.db"
    with Store.open(db, tasks_file=board) as st:
        st.upsert_memory({"id": "L1", "text": "local only"})
        st.index_event("B", 1, kind="start")
        st.upsert_graph_file("src/a.py", "h1", [{"id": "src/a.py:f", "name": "f"}], [])
        st.set_summary("src/", "h1", "the src")
        st.upsert_library({"id": "L012", "kind": "checklist", "title": "t", "stack": ["python"]})
    with Store(db) as st:  # no rebuild: everything must already be on disk
        assert st.get_task("B")["title"] == "title B"
        assert {m["id"] for m in st.list_memory()} == {"M001", "L1"}
        assert st.last_event_seq("B") == 1
        assert st.graph_file_hash("src/a.py") == "h1"
        assert st.get_summary("src/") == "the src"
        assert st.list_library()[0]["id"] == "L012"


def test_board_memory_replaced_local_kept_and_uses_survive(store, board):
    store.upsert_memory({"id": "L1", "text": "local"})
    store.bump_memory_use("M001", 3)
    write_board(board, [task("A")], memory=[
        {"id": "M001", "text": "use WAL!", "paths": [], "kinds": [], "source": "T1", "at": ""},
        {"id": "M002", "text": "new", "paths": [], "kinds": ["backend"], "source": "T2", "at": ""}])
    store.ensure_fresh()
    mem = {m["id"]: m for m in store.list_memory()}
    assert set(mem) == {"M001", "M002", "L1"}
    assert mem["M001"]["text"] == "use WAL!" and mem["M001"]["uses"] == 3
    assert mem["L1"]["origin"] == "local" and mem["M002"]["kinds"] == ["backend"]
    write_board(board, [task("A")], memory=[])
    store.ensure_fresh()
    assert [m["id"] for m in store.list_memory()] == ["L1"]


def test_claim_goes_through_git_push_then_resyncs(store, board):
    calls = []

    def fake_push(mutate_fn, message):
        # stands in for common.push_tasks_with_retry: load, mutate, save
        data = yaml.safe_load(board.read_text(encoding="utf-8"))
        data = mutate_fn(data)
        write_board(board, data["tasks"], data.get("memory"))
        calls.append(message)
        return data

    def claim(data):
        for t in data["tasks"]:
            if t["id"] == "B":
                t.update(status="in_progress", owner="me", branch="task/B")
        return data

    out = store.claim_via_git(claim, "claim B", push=fake_push)
    assert calls == ["claim B"]
    assert next(t for t in out["tasks"] if t["id"] == "B")["owner"] == "me"
    assert store.get_task("B")["status"] == "in_progress"
    assert store.eligible_tasks() == []


def test_events_index_cursor(store):
    for seq in (1, 2, 3):
        store.index_event("B", seq, ts=f"t{seq}", kind="tool", file="B.jsonl", offset=seq * 10)
    assert [e["seq"] for e in store.events_after("B", 1)] == [2, 3]
    assert store.events_after("B", 0, limit=1)[0]["offset"] == 10
    assert store.events_after("other") == []
    assert store.last_event_seq("B") == 3 and store.last_event_seq("x") == 0


def test_graph_reindex_replaces_only_that_file(store):
    store.upsert_graph_file("a.py", "h1",
                            [{"id": "a:f", "name": "f", "kind": "function", "line_start": 1, "line_end": 3,
                              "doc": "x"}, {"id": "a:g", "name": "g"}],
                            [{"src": "a:f", "dst": "a:g", "kind": "calls"}])
    store.upsert_graph_file("b.py", "h9", [{"id": "b:h", "name": "h"}], [{"src": "b:h", "dst": "a:f"}])
    assert store.graph_nodes(name="f")[0]["doc"] == "x"
    assert store.graph_edges(dst="a:f") == [{"src": "b:h", "dst": "a:f", "kind": "", "path": "b.py"}]
    store.upsert_graph_file("a.py", "h2", [{"id": "a:f2", "name": "f2"}], [])
    assert store.graph_file_hash("a.py") == "h2"
    assert [n["id"] for n in store.graph_nodes(path="a.py")] == ["a:f2"]
    assert store.graph_edges(src="a:f") == []
    assert len(store.graph_edges(dst="a:f")) == 1  # b.py's edge untouched
    store.remove_graph_file("b.py")
    assert store.graph_nodes(path="b.py") == [] and store.graph_edges() == []
    assert store.graph_files() == {"a.py": "h2"}


def test_summary_invalidated_by_hash(store):
    store.set_summary("src/api/", "h1", "API routes", model="qwen")
    assert store.get_summary("src/api/", "h1") == "API routes"
    assert store.get_summary("src/api/", "h2") is None


def test_library_filters(store):
    store.upsert_library({"id": "L1", "kind": "checklist", "title": "a", "stack": ["python"], "body": "b"})
    store.upsert_library({"id": "L2", "kind": "recipe", "title": "b", "stack": ["js"]})
    assert [x["id"] for x in store.list_library(stack="python")] == ["L1"]
    assert [x["id"] for x in store.list_library(kind="recipe")] == ["L2"]
    assert store.list_library(stack="python")[0]["body"] == "b"


def test_failed_transaction_rolls_back(store):
    with pytest.raises(ZeroDivisionError):
        with store.transaction():
            store.set_meta("k", "v")
            1 / 0
    assert store.get_meta("k") is None


def test_two_connections_share_state(tmp_path, board):
    db = tmp_path / "shared.db"
    a = Store.open(db, tasks_file=board)
    b = Store(db, tasks_file=board)
    a.index_event("B", 7)
    assert b.last_event_seq("B") == 7
    a.close(); b.close()


def test_default_db_path(tmp_path, monkeypatch):
    monkeypatch.setenv("CAUCE_STATE_DB", str(tmp_path / "x.db"))
    assert default_db_path() == tmp_path / "x.db"
    monkeypatch.delenv("CAUCE_STATE_DB")
    monkeypatch.delenv("CAUCE_TARGET_REPO", raising=False)
    p = default_db_path()
    assert p.parent == main_checkout() / "orchestration" / "state"
    assert p.name == f"{main_checkout().name}.db"


def test_main_checkout_resolves_linked_worktree(tmp_path):
    main = tmp_path / "proj"
    gitdir = main / ".git" / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..\n")
    wt = tmp_path / "proj-task-X"
    (wt / "orchestration").mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {gitdir}\n")
    assert main_checkout(wt / "orchestration") == main.resolve()
    assert main_checkout(main) == main.resolve()
