"""G04: real graph and persistent store, no live models."""
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.graph_index import GraphIndex, summaries
from core.payload.registry import script
from core.store import Store


def opened(root):
    return Store.open(root / "state.db", tasks_file=root / "missing.yaml", rebuild=False)


@pytest.fixture
def index(tmp_path, monkeypatch):
    monkeypatch.delenv("CAUCE_NO_HEADLESS", raising=False)
    (tmp_path / "a.py").write_text("def add(a, b): return a + b\n")
    (tmp_path / "b.py").write_text("import a\n")
    with opened(tmp_path) as store:
        graph = GraphIndex(store, tmp_path)
        graph.reindex()
        yield graph


def test_persistence_changes_and_removal(index, monkeypatch):
    model = Mock(side_effect=[("Adds\n  numbers. ", "local"), ("Imports a.", "local"),
                              ("Subtracts.", "local")])
    monkeypatch.setattr(summaries, "_generate", model)
    assert summaries.refresh(index) == ["a.py", "b.py"]
    with opened(index.root) as store:
        graph = GraphIndex(store, index.root)
        assert summaries.refresh(graph) == []
        assert summaries.cached_modules(store, ["a.py", "a.py"]) == [
            {"path": "a.py", "summary": "Adds numbers."}]
        (graph.root / "a.py").write_text("def sub(a, b): return a - b\n")
        changed = graph.reindex(changed=True)
        assert summaries.cached_modules(store, ["a.py", "b.py"]) == [
            {"path": "b.py", "summary": "Imports a."}]
        assert summaries.refresh(graph, changed) == ["a.py"]
        assert store.get_summary("a.py", store.graph_file_hash("a.py")) == "Subtracts."
        (graph.root / "a.py").unlink()
        assert summaries.refresh(graph, graph.reindex(changed=True)) == []
        assert summaries.cached_modules(store, ["a.py"]) == []
        assert model.call_count == 3


def test_stale_source_and_concurrent_reindex(index, monkeypatch):
    (index.root / "a.py").write_text("pass\n")

    def generate(prompt):
        assert "b.py" in prompt
        index.store.remove_graph_file("b.py")
        return "obsolete", "local"

    monkeypatch.setattr(summaries, "_generate", generate)
    assert summaries.refresh(index) == []
    assert index.store.get_summary("b.py") is None


@pytest.fixture
def opencode(monkeypatch, index):
    monkeypatch.setenv("CAUCE_OPENCODE_MODEL", "ollama/local")
    monkeypatch.setattr(summaries.shutil, "which", lambda name: "/bin/opencode")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "Adds."))
    monkeypatch.setattr(subprocess, "run", run)
    return run


def test_opencode(index, opencode):
    assert summaries.refresh(index, "a.py") == ["a.py"]
    argv = opencode.call_args.args[0]
    assert argv[:-1] == ["opencode", "run", "-m", "ollama/local"]
    assert "a.py" in argv[-1] and "def add" in argv[-1]
    assert index.store.conn.execute("SELECT model FROM summaries").fetchone()[0] == "ollama/local"


def test_retry_failures(index, opencode):
    opencode.side_effect = [subprocess.TimeoutExpired("opencode", 1),
                            subprocess.CompletedProcess([], 1, "error"),
                            subprocess.CompletedProcess([], 0, " \n"),
                            subprocess.CompletedProcess([], 0, "OK")]
    for _ in range(3):
        assert summaries.refresh(index, ["a.py"]) == []
        assert index.store.get_summary("a.py") is None
    assert summaries.refresh(index, ["a.py"]) == ["a.py"]


def test_headless_fallback(index, monkeypatch):
    helper = Mock(return_value="Imports a.")
    monkeypatch.setattr(script("headless"), "run_headless", helper)
    monkeypatch.setattr(summaries.shutil, "which", lambda name: None)
    assert summaries.refresh(index, ["b.py"]) == ["b.py"]
    helper.assert_called_once()
    assert index.store.get_summary("b.py") == "Imports a."


def test_no_implicit_provider(index, opencode, monkeypatch):
    monkeypatch.delenv("CAUCE_OPENCODE_MODEL")
    with pytest.raises(ValueError, match="CAUCE_OPENCODE_MODEL"):
        summaries.refresh(index)
    opencode.assert_not_called()


def test_cli(index, monkeypatch, capsys):
    from core.graph_index.summaries import __main__ as cli

    monkeypatch.setattr(cli, "_git", lambda *_: str(index.root))
    monkeypatch.setattr(cli, "Store", Mock(open=lambda **kwargs: opened(index.root)))
    monkeypatch.setattr(sys, "argv", ["summaries", "b.py"])
    monkeypatch.setattr(summaries, "_generate", lambda prompt: ("Imports a.", "local"))
    assert cli.main() == 0
    assert "Generated 1" in capsys.readouterr().out
    assert index.store.get_summary("b.py") == "Imports a."
    assert index.store.get_summary("a.py") is None
