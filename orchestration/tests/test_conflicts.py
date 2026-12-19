"""G05 checks with a real graph and local, disposable Git history."""
from pathlib import Path
import subprocess
import sys

import pytest

ORCH = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ORCH), str(ORCH / "scripts")]
from core.conflicts import affected_tests, changed_ranges, find_conflict
from core.graph_index import GraphIndex
from core.store import Store
import finish_task


@pytest.fixture
def project(tmp_path):
    (tmp_path / "left.py").write_text("def a(): return 1\ndef b(): return 2\n")
    (tmp_path / "right.py").write_text("def c(): return 3\n")
    (tmp_path / "api.py").write_text(
        "from left import a\nfrom right import c\ndef both(): return a() + c()\n")
    (tmp_path / "test_api.py").write_text(
        "from api import both\ndef test_sum(): assert both() == 4\n")
    (tmp_path / "b_test.py").write_text(
        "from left import b\ndef test_b(): assert b() == 2\n")
    (tmp_path / "contest.py").write_text("from left import a\ndef use(): return a()\n")
    return tmp_path


def test_shared_caller_and_direct_scopes(project):
    with Store.open(":memory:", rebuild=False) as store:
        index = GraphIndex(store, project)
        index.reindex()
        task = {"id": "A", "scope": ["left.py"]}
        peer = {"id": "B", "scope": ["right.py"]}
        unrelated = {"scope": ["unindexed/"]}
        assert find_conflict(task, [task.copy(), unrelated, peer], index) is peer
        assert find_conflict(peer, [{"scope": ["b_test.py"]}], index) is None
        assert find_conflict(unrelated, [{"scope": ["unindexed/file.txt"]}])
        assert not find_conflict(unrelated, [{"scope": ["unindexed2/file.txt"]}])
        assert affected_tests(index, {"left.py": [range(1, 2)]}) == ["test_api.py"]
        assert affected_tests(index, {"left.py": [range(2, 3)]}) == ["b_test.py"]


def test_zero_context_ranges():
    assert changed_ranges("@@ -1,0 +2,2 @@\n@@ -8 +9,0 @@ deleted\n") == (
        [range(8, 9)], [range(2, 4)])


@pytest.mark.parametrize("new", ["def a(): return 9\ndef b(): return 2\n", "def b(): return 2\n"])
def test_committed_change_and_removal(project, monkeypatch, new):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.org",
                        *args], cwd=project, check=True)

    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-qm", "base")
    branch = project.parent / (project.name + "-branch")
    git("worktree", "add", "-q", "-b", "task/A", str(branch))
    (branch / "left.py").write_text(new)
    git("-C", str(branch), "commit", "-qam", "change a")
    # Main moved independently. Its first line now belongs to b.
    (project / "left.py").write_text("def b(): return 2\ndef a(): return 1\n")
    git("commit", "-qam", "reorder on main")
    monkeypatch.setattr(finish_task, "run_git",
                        lambda args: subprocess.run(["git", *args], cwd=project, check=True,
                                                    text=True, capture_output=True))
    task = {"branch": "task/A", "test_paths": []}
    assert finish_task.tests_for_task(task, "main", branch) == ["test_api.py"]
    assert not task["test_paths"]


def test_explicit_wins_and_missing_graph_warns(monkeypatch, tmp_path, capsys):
    def unavailable(*args):
        raise RuntimeError("no graph")
    monkeypatch.setattr(finish_task, "graph_tests", unavailable)
    task = {"branch": "task/A", "test_paths": ["special.py"]}
    assert finish_task.tests_for_task(task, "main", tmp_path) == ["special.py"]
    assert not capsys.readouterr().out
    del task["test_paths"]
    assert finish_task.tests_for_task(task, "main", tmp_path) == []
    assert "no graph" in capsys.readouterr().out
