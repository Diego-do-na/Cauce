"""G02 integration tests with disposable repositories and real SQLite stores."""
import ast
import os
from pathlib import Path
import subprocess
import sys

import pytest

ORCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ORCH))
from core.graph_index import GraphIndex, builders
from core.store import Store
from cauce_graph import CodeGraph, GraphEdge, GraphNode, build_graph


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib/__init__.py").write_text("")
    (tmp_path / "lib/math.py").write_text("def twice(x): return 2*x\n")
    (tmp_path / "api.py").write_text(
        "from lib.math import twice as calc, twice\n"
        "def run():\n    a = calc(1)\n    return a + twice(2)\n"
        "constants = (b'abc', 2j, ...)\n"
    )
    (tmp_path / "main.py").write_text("import api\ndef start(): return api.run()\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
        "commit", "-qm", "initial")
    return tmp_path


def opened(root):
    return Store.open(root / "graph.db", tasks_file=root / "missing.yaml", rebuild=False)


def test_persisted_queries(repo):
    with opened(repo) as store:
        index = GraphIndex(store, repo)
        assert len(index.reindex()) == 4
        assert store.graph_file_hash("api.py") == git(repo, "rev-parse", "HEAD:api.py")
    with opened(repo) as store:
        index = GraphIndex(store, repo)
        assert index.index_commit == git(repo, "rev-parse", "HEAD")
        hit, = index.locate("TwiCE")
        assert hit["path"] == "lib/math.py" and hit["line_start"] == 1
        assert index.callers(hit["id"]) == ["py:api:run"]
        assert index.impact(["lib/"]) == ["py:" + k for k in build_graph(repo).impact(["lib/"])]
        assert "def twice" in index.slice(["lib/"], 100)
        assert "def twice" in index.slice(hit["id"])
        assert len(index.slice(".", 54)) <= 54
        assert index.slice(".", 0) == ""
        run, = store.graph_nodes(name="run")
        assert len(run["calls"]) == 2


def test_only_dirty_blobs_parsed_and_unchanged_callers_relinked(repo, monkeypatch):
    with opened(repo) as store:
        GraphIndex(store, repo).reindex()
    parsed = []
    parse = ast.parse

    def record(source, filename="<unknown>", *args, **kwargs):
        if isinstance(source, bytes):
            parsed.append(filename)
        return parse(source, filename, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", record)
    with opened(repo) as store:
        index = GraphIndex(store, repo)
        assert index.reindex(changed=True) == []
        path = repo / "lib/math.py"
        path.write_text("def other(): pass\n")
        assert index.reindex(changed=True) == ["lib/math.py"]
        assert parsed == ["lib/math.py"]
        assert index.callers("lib.math:twice") == []
        assert index.locate("twice") == []
        path.write_text("def twice(x): return x+x\n")
        index.reindex(changed=True)
        assert index.callers("lib.math:twice") == ["py:api:run"]
        path.unlink()
        assert index.reindex(changed=True) == ["lib/math.py"]
        assert parsed == ["lib/math.py"] * 2
        assert not store.graph_edges(dst="py:lib.math:twice")
        assert not store.graph_file_hash("lib/math.py")


def test_rollback_and_invalid_source(repo, monkeypatch):
    with opened(repo) as store:
        index = GraphIndex(store, repo)
        index.reindex()
        before = store.graph_files()
        (repo / "main.py").unlink()
        (repo / "api.py").write_text("def (")
        with monkeypatch.context() as patch:
            def fail(*args):
                raise RuntimeError("write failed")
            patch.setattr(store, "upsert_graph_file", fail)
            with pytest.raises(RuntimeError, match="write failed"):
                index.reindex(True)
        assert store.graph_files() == before
        assert index.callers("api:run") == ["py:main:start"]
        index.reindex(True)
        assert not index.locate("api:run")
        assert index.reindex(True) == []


def test_js_collision_and_incremental_import(repo, monkeypatch):
    batches = []

    def fake_js(root):
        paths = sorted(p.name for p in Path(root).glob("*.ts"))
        batches.append(paths)
        nodes = [GraphNode(id=f"{p[:-3]}:run", module=p[:-3], file=p, name="run",
                           kind="function", line=1, start=1, end=1) for p in paths]
        edges = [GraphEdge(src="use:run", dst="./api.run", kind="external", line=1)
                 ] if "use.ts" in paths else []
        return CodeGraph(files=paths, nodes=nodes, edges=edges)

    monkeypatch.setattr(builders, "build_js_graph", fake_js)
    (repo / "api.ts").write_text("export function run() {}")
    with opened(repo) as store:
        index = GraphIndex(store, repo)
        index.reindex()
        (repo / "use.ts").write_text("import {run as f} from './api'; function run(){ f() }")
        index.reindex(True)
        assert batches == [["api.ts"], ["use.ts"]]
        assert index.callers("js:api:run") == ["js:use:run"]
        assert index.callers("py:api:run") == ["py:main:start"]
        (repo / "api.ts").unlink()
        index.reindex(True)
        assert not index.callers("js:api:run")


def test_cli(repo):
    env = dict(os.environ, PYTHONPATH=str(ORCH), CAUCE_STATE_DB=str(repo / "graph.db"))
    command = [sys.executable, "-m", "core.graph_index", "reindex"]
    for flags, count in [([], 4), (["--changed"], 0)]:
        output = subprocess.check_output(command + flags, cwd=repo, env=env, text=True)
        assert output.startswith(f"{count} files")
    with opened(repo) as store:
        assert GraphIndex(store, repo).callers("api:run") == ["py:main:start"]
