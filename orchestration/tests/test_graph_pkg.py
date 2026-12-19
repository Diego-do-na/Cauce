"""Public API and trust boundaries of the standalone graph package."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "libs/cauce_graph"))
from cauce_graph import CodeGraph, build_graph, build_js_graph
from cauce_graph.reach import changed_nodes, find_paths
from cauce_graph.schemas.graph import EntryPoint, SinkHit


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib/__init__.py").write_text("")
    (tmp_path / "lib/math.py").write_text("def twice(x):\n    return x * 2\n")
    (tmp_path / "api.py").write_text(
        "from lib.math import twice as scale\n"
        "def run():\n    return scale(1) + scale(2)\n"
        "def unrelated(): pass\n"
    )
    (tmp_path / "main.py").write_text(
        "import api\ndef start():\n    return api.run()\n"
        f"open({str(tmp_path / 'executed')!r}, 'w')\n"
    )
    return tmp_path


def test_queries(repo):
    graph = build_graph(repo)
    assert not (repo / "executed").exists()
    assert graph.callers("lib.math:twice") == ["api:run"]
    assert graph.callees("api:run") == ["lib.math:twice"]
    assert graph.callers("unknown") == graph.callees("unknown") == []
    affected = graph.impact(["lib/math.py"])
    assert affected == ["api:run", "lib.math:<module>", "lib.math:twice", "main:start"]
    assert set(affected) <= set(graph.impact(["lib/"]))
    assert graph.impact(["missing"]) == []
    assert graph.model_dump_json() == build_graph(repo).model_dump_json()


def test_cycles(tmp_path):
    (tmp_path / "a.py").write_text("import b\ndef f(): b.g()")
    (tmp_path / "b.py").write_text("import a\ndef g(): a.f()")
    assert build_graph(tmp_path).impact(["a.py"]) == ["a:<module>", "a:f", "b:g"]


def test_slice_and_reload(repo):
    graph = CodeGraph.model_validate_json(build_graph(repo).model_dump_json()).bind(repo)
    ids = ["api:run", "api:run", "lib.math:twice"]
    text = graph.slice(ids, 500)
    assert text.count("def run") == 1
    assert "unrelated" not in text and "return x * 2" in text
    for budget in range(len(text)):
        assert len(graph.slice(ids, budget)) <= budget
    (repo / "api.py").unlink()
    (repo / "api.py").symlink_to(repo / "main.py")
    assert graph.slice(["api:run"], 500) == ""


def test_limits_and_skips(tmp_path):
    for name in ["a.py", "b.py"]:
        (tmp_path / name).write_text("pass")
    (tmp_path / "bad.py").write_text("def !")
    (tmp_path / "link.py").symlink_to(tmp_path / "a.py")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules/x.py").write_text("pass")
    (tmp_path / "loop").symlink_to(tmp_path)
    graph = build_graph(tmp_path)
    assert graph.files == ["a.py", "b.py"]
    assert [s.file for s in graph.skipped] == ["bad.py", "link.py"]
    assert not build_graph(tmp_path, max_file_bytes=3).files
    for caps in [{"max_files": 1}, {"max_total_bytes": 7}]:
        graph = build_graph(tmp_path, **caps)
        assert graph.truncated and graph.files == ["a.py"]


def test_optional_reach(repo):
    graph = build_graph(repo)
    changed, outside = changed_nodes(graph, {"api.py": [3]})
    assert changed == ["api:run"] and not outside
    assert not find_paths(graph, changed).paths
    entry = EntryPoint(node="main:start", kind="declared", oracle_name="start")
    sink = SinkHit(node="lib.math:twice", target="example", category="test", vuln_class="test", line=2)
    report = find_paths(graph, changed, entries=[entry], sinks=[sink])
    assert report.paths[0].to_sink == ["api:run", "lib.math:twice"]


def test_js_manifest(tmp_path, monkeypatch):
    (tmp_path / "a.ts").write_text("throw Error()")
    (tmp_path / "b.js").write_text("x" * 50)
    (tmp_path / "link.js").symlink_to(tmp_path / "a.ts")

    def run(command, *, input, **kwargs):
        assert "--read-only" in command and command[command.index("--network") + 1] == "none"
        assert str(tmp_path) not in " ".join(command)
        assert json.loads(input) == {"files": [{"rel": "a.ts", "source": "throw Error()"}]}
        return subprocess.CompletedProcess(command, 0, b'{"schema_version":"1","files":["a.ts"]}')

    monkeypatch.setattr(subprocess, "run", run)
    graph = build_js_graph(tmp_path, max_file_bytes=20)
    assert graph.files == ["a.ts"]
    assert {item.file for item in graph.skipped} == {"link.js", "b.js"}


def test_nested_slice(tmp_path):
    (tmp_path / "nested.py").write_text(
        "def outer():\n    def inner(): return 42\n    return inner()\n"
    )
    graph = build_graph(tmp_path)
    text = graph.slice(["nested:outer.<locals>.inner", "nested:outer"], 500)
    assert "def outer" in text and text.count("def inner") == 1
