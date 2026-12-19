"""G03: MCP graph tools (locate, impact, slice) and the payload's context.graph
section, over a real G02 index built from a disposable Python-only repo (no
Docker, no MCP client: tools are called directly through the registry)."""

import importlib
import subprocess
import sys
from pathlib import Path

import pytest

ORCH = Path(__file__).resolve().parents[1]
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

from core.contract import validate_next_task  # noqa: E402
from core.graph_index import GraphIndex  # noqa: E402
from core.mcp import backend, get, list_tools  # noqa: E402
from core.mcp.backend import Backend  # noqa: E402
from core.payload import build_task_payload  # noqa: E402
from core.store import Store  # noqa: E402


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def task(tid, status="todo", deps=(), scope=(), **kw):
    t = {"id": tid, "title": f"title {tid}", "description": f"do {tid}", "scope": list(scope),
         "depends_on": list(deps), "test_paths": [], "suggested_model": "sonnet",
         "status": status, "owner": None, "branch": None, "claimed_at": None, "done_at": None}
    t.update(kw)
    return t


def claimed(tid, deps=(), scope=()):
    return task(tid, "claimed", deps, scope, owner="diego-claude", branch=f"task/{tid}",
                claimed_at="2026-12-18T05:00:00+00:00")


def board():
    return {"tasks": [task("A", "done", scope=["lib/"], done_at="2026-12-18T00:00:00+00:00"),
                      claimed("B", ["A"], ["api.py"]),
                      claimed("N", [], ["newpkg/"])],
            "memory": []}


@pytest.fixture
def graph_section():
    # Imported lazily: a module-level import of a core.payload.sections submodule
    # rebinds core.payload.sections (also an exported function) during collection
    # and breaks test_payload.py's `from core.payload import sections`.
    return importlib.import_module("core.payload.sections.graph")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "lib").mkdir(parents=True)
    (root / "lib/__init__.py").write_text("")
    (root / "lib/math.py").write_text('"""Small math helpers."""\n\ndef twice(x):\n    return 2 * x\n')
    (root / "api.py").write_text('"""HTTP-ish API layer."""\nfrom lib.math import twice\n\n'
                                 "def run():\n    return twice(2)\n")
    (root / "main.py").write_text("import api\n\ndef start():\n    return api.run()\n")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
        "commit", "-qm", "init")
    return root


@pytest.fixture
def store(tmp_path, repo):
    st = Store.open(tmp_path / "graph.db", tasks_file=tmp_path / "missing.yaml", rebuild=False)
    GraphIndex(st, repo).reindex()
    yield st
    st.close()


@pytest.fixture
def be(store, repo):
    prev = backend.use(Backend(store=store, root=repo, runner=lambda *a: None, owner="t"))
    yield backend.get()
    backend.use(prev)


# -- MCP tools -----------------------------------------------------------------

def test_tools_registered():
    names = {t.name for t in list_tools()}
    assert {"locate", "impact", "slice"} <= names
    assert all(get(n).description for n in ("locate", "impact", "slice"))


def test_locate(be, repo):
    out = get("locate").fn("twice")
    assert out["index_commit"] == git(repo, "rev-parse", "HEAD")
    first = out["matches"][0]
    assert first["path"] == "lib/math.py" and first["ref"] == "lib/math.py:twice"
    assert first["line_start"] == 3 and first["kind"] == "function"
    assert get("locate").fn("API.PY", limit=1)["truncated"] is True
    with pytest.raises(ValueError):
        get("locate").fn("  ")


def test_impact_by_path_and_by_id(be):
    out = get("impact").fn(["lib/math.py"])
    assert {"lib/math.py:twice", "api.py:run", "main.py:start"} <= set(out["impact"])
    assert {"api.py", "lib/math.py", "main.py"} <= set(out["files"])
    by_id = get("impact").fn(["py:api:run"])["impact"]
    assert set(by_id) == {"api.py:run", "main.py:start"}
    with pytest.raises(ValueError):
        get("impact").fn([])


def test_slice(be):
    out = get("slice").fn(["lib/"], budget=4000)
    assert "def twice" in out["slice"] and out["chars"] == len(out["slice"])
    assert "def twice" in get("slice").fn(["py:lib.math:twice"])["slice"]
    assert len(get("slice").fn(["."], budget=60)["slice"]) <= 60


def test_empty_index_says_how_to_build_it(tmp_path, repo):
    st = Store.open(tmp_path / "empty.db", tasks_file=tmp_path / "missing.yaml", rebuild=False)
    prev = backend.use(Backend(store=st, root=repo, runner=lambda *a: None, owner="t"))
    try:
        with pytest.raises(ValueError, match="reindex"):
            get("locate").fn("twice")
    finally:
        backend.use(prev)
        st.close()


# -- payload section -------------------------------------------------------------

def test_payload_graph_section(store, repo):
    p = build_task_payload("B", board(), store=store, root=repo, use_cache=False)
    assert validate_next_task(p) == []
    g = p["context"]["graph"]
    assert g["index_commit"] == git(repo, "rev-parse", "HEAD")
    assert "def run" in g["slice"]            # the task's own scope
    assert "def twice" in g["slice"]          # the dependency's code it calls
    assert g["impact"] == ["main.py:start"]   # callers outside the scope only
    mods = {m["path"]: m["summary"] for m in g["modules"]}
    assert mods["api.py"] == "HTTP-ish API layer."
    assert mods["lib/math.py"] == "Small math helpers."


def test_stored_summary_wins_when_current(store, repo, graph_section):
    store.set_summary("api.py", store.graph_file_hash("api.py"), "Summary from G04")
    store.set_summary("lib/math.py", "stale-hash", "Old summary")
    assert graph_section.module_summary(store, repo, "api.py") == "Summary from G04"
    assert graph_section.module_summary(store, repo, "lib/math.py") == "Small math helpers."


def test_falls_back_when_index_knows_nothing(tmp_path, store, repo, graph_section):
    # Task scope not indexed (new package) -> context_pack fallback, no impact.
    p = build_task_payload("N", board(), store=store, root=repo, use_cache=False)
    assert validate_next_task(p) == []
    assert (p["context"].get("graph") or {}).get("impact", []) == []
    # Empty index -> fallback too.
    st = Store.open(tmp_path / "empty.db", tasks_file=tmp_path / "missing.yaml", rebuild=False)
    try:
        assert graph_section.build(_ctx(st, repo), 2000) is None
    finally:
        st.close()
    assert graph_section.build(_ctx(store, None), 2000) is None


def test_reindex_changes_cache_key(store, repo, graph_section):
    before = graph_section.index_revision(store)
    (repo / "api.py").write_text("def run():\n    return 1\n")
    GraphIndex(store, repo).reindex(changed=True)
    assert graph_section.index_revision(store) != before


def test_section_respects_budget(store, repo, graph_section):
    out = graph_section.build(_ctx(store, repo), 300)
    assert out is not None and len(out["slice"]) <= 300


def _ctx(st, root):
    from core.payload.registry import Ctx  # noqa: PLC0415
    data = board()
    return Ctx(task=data["tasks"][1], data=data, root=root, commit="c", store=st)
