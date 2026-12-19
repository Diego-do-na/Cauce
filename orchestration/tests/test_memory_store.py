"""M01: persistent memory through real Store rebuilds and legacy board entries."""

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory import MemoryStore, extract_lessons  # noqa: E402
from core.store import Store  # noqa: E402
import memory as legacy  # noqa: E402


TASK = {"id": "T2", "scope": ["src/api.py"], "kind": "backend", "depends_on": ["T1"]}


@pytest.fixture
def board(tmp_path):
    (tmp_path / "src").mkdir()
    data = {"tasks": []}
    legacy.add_entry(data, "Shared advice", at="2026-12-18")
    legacy.add_entry(data, "API advice", paths=["src/"], source="T1")
    path = tmp_path / "tasks.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


@pytest.fixture
def memory(tmp_path, board):
    with Store.open(tmp_path / "state.db", tasks_file=board) as store:
        yield MemoryStore(store, tmp_path)


def test_legacy_layers_and_resume(memory, board, tmp_path):
    original = board.read_bytes()
    memory.remember("Backend advice", kinds=["backend"])
    memory.remember("Dependency advice", kinds=["docs"], source="T1")
    memory.remember("Unrelated", kinds=["docs"])
    memory.remember("Already in handoff", source="T2")
    memory.remember("Continue here", source="T2", task_id="T2")
    memory.remember("Private", task_id="T3")
    assert memory.deliver(TASK) == (
        ["Shared advice"], ["Continue here", "API advice", "Dependency advice", "Backend advice"])
    with Store.open(tmp_path / "state.db", tasks_file=board) as reopened:
        selected = MemoryStore(reopened, tmp_path).relevant_memory(TASK)
        assert [e["layer"] for e in selected] == ["work", "task", "task", "task", "project"]
        assert all(e["uses"] == 1 for e in selected)
        assert len(reopened.list_memory(origin="board")) == 2
    assert board.read_bytes() == original
    assert extract_lessons("## Lessons\n- A\n## Other\nB") == ["A"]


def test_dedup_on_save_and_after_pull(memory, board):
    assert memory.remember("  SHARED\n advice. ") is None
    assert memory.remember("   ") is None
    text = "Run the database migrations before starting the worker"
    assert memory.remember(text)
    assert memory.remember(text.replace("the worker", "workers")) is None
    assert memory.remember("Never run the database migrations before starting the worker")
    assert memory.remember(text, task_id="A")
    assert memory.remember(text, task_id="B")
    data = yaml.safe_load(board.read_text())
    legacy.add_entry(data, text)
    board.write_text(yaml.safe_dump(data))
    assert memory.deliver(TASK)[0].count(text) == 1
    assert len(memory.store.list_memory(origin="board")) == 3


def test_expiry_all_paths_and_checkout_changes(memory, tmp_path):
    folder = tmp_path / "src"
    other = tmp_path / "other"
    other.touch()
    entry = memory.remember("Two paths", paths=["src/", "other"])
    memory.remember("No paths", kinds=["backend"])
    folder.rmdir()
    assert memory.expire() == []
    assert memory.deliver(TASK) == (["Shared advice"], ["No paths"])
    other.unlink()
    assert memory.expire() == [entry["id"]]
    assert memory.expire() == []
    assert len(memory.store.list_memory(origin="board")) == 2
    folder.mkdir()
    assert "API advice" in memory.deliver(TASK)[1]


def test_feedback_budget_and_refresh(memory, board, tmp_path):
    assert memory.relevant_memory(TASK, budget=21) == []
    assert memory.deliver(TASK, budget=22) == ([], ["API advice"])
    assert memory.deliver(TASK, max_items=0) == ([], [])
    assert [e["uses"] for e in memory.relevant_memory(TASK)] == [1, 0]
    memory.remember("New", task_id="T2")
    assert memory.deliver(TASK, max_items=1) == ([], ["API advice"])
    memory.record_avoided_failure("M001")
    with pytest.raises(KeyError):
        memory.record_avoided_failure("missing")
    with Store.open(tmp_path / "state.db", tasks_file=board) as reopened:
        ranked = MemoryStore(reopened, tmp_path).relevant_memory(TASK)
        assert [(e["uses"], e["avoided"]) for e in ranked] == [(0, 1), (2, 0), (0, 0)]


@pytest.mark.parametrize("change", ["not run", "run --fast", "run src/b", "run 2"])
def test_similar_but_distinct_instructions(memory, change):
    template = "Before deploying this application always {} the database migration check"
    assert memory.remember(template.format("run"))
    assert memory.remember(template.format(change))
