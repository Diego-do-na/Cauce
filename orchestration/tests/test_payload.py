"""C04: next_task payload builder (core.payload)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ORCH = Path(__file__).resolve().parents[1]
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

from core.contract import validate_next_task  # noqa: E402
from core.payload import (TARGETS, TOTAL_BUDGET, build_task_payload, fit, invalidate_cache,  # noqa: E402
                          payload_json, register, sections, size, unregister)
from core.payload.sections.rules import RULES  # noqa: E402
from core.store import Store  # noqa: E402

ORDER = ["schema_version", "rules", "project_memory", "library", "task", "context", "claim"]


def task(tid, status="todo", deps=(), **kw):
    t = {"id": tid, "title": f"title {tid}", "description": f"do {tid}", "scope": [f"src/{tid}/"],
         "depends_on": list(deps), "test_paths": [f"tests/test_{tid}.py"], "suggested_model": "sonnet",
         "status": status, "owner": None, "branch": None, "claimed_at": None, "done_at": None}
    t.update(kw)
    return t


def claimed(tid, deps=(), **kw):
    return task(tid, "claimed", deps, owner="diego-claude", branch=f"task/{tid}",
                claimed_at="2026-12-18T05:00:00+00:00", **kw)


MEMORY = [
    {"id": "M001", "text": "Project wide lesson", "paths": [], "kinds": [], "source": "X", "at": ""},
    {"id": "M002", "text": "Scoped lesson for B", "paths": ["src/B/"], "kinds": [], "source": "X", "at": ""},
    {"id": "M003", "text": "Lesson about unrelated code", "paths": ["src/Q/"], "kinds": [], "source": "X", "at": ""},
]


def board(**over):
    a = task("A", "done", owner="diego-codex", done_at="2026-12-18T00:00:00+00:00",
             handoff={"files": ["src/A/a.py"], "commits": ["abc A: thing"], "notes": "A notes",
                      "card": "- `a(x) -> int` in src/A/a.py"})
    data = {"tasks": [a, claimed("B", ["A"]), claimed("C", ["A", "B"]), task("D")], "memory": MEMORY}
    data.update(over)
    return data


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "src" / "A").mkdir(parents=True)
    (root / "src" / "B").mkdir(parents=True)
    (root / "src" / "A" / "a.py").write_text("def a(x: int) -> int:\n    return x\n")
    (root / "src" / "B" / "b.py").write_text("def b():\n    pass\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(git + ["commit", "-qm", "init"], cwd=root, check=True)
    return root


@pytest.fixture
def store(tmp_path):
    p = tmp_path / "tasks.yaml"
    p.write_text(yaml.safe_dump(board(), sort_keys=False), encoding="utf-8")
    st = Store.open(tmp_path / "state.db", tasks_file=p)
    yield st
    st.close()


# -- contract -----------------------------------------------------------------

def test_minimal_payload_validates_with_fixed_order():
    p = build_task_payload(claimed("B", ["A"]), board(), commit="c1")
    assert validate_next_task(p) == []
    assert list(p) == ORDER
    assert list(p["context"])[:2] == ["task_memory", "deps_handoffs"]
    assert p["rules"] == RULES
    assert p["library"] == []
    assert p["context"]["graph"] is None  # no root: no code map, no graph index
    assert p["task"]["permissions"] == {"write": ["src/B/"], "network": False}
    assert p["claim"]["branch"] == "task/B"
    assert p["claim"]["owner"] == "diego-claude" and p["claim"]["agent"] == "claude"
    assert p["claim"]["claimed_at"] == "2026-12-18T05:00:00+00:00"
    assert payload_json(p).index('"rules"') < payload_json(p).index('"task"')


def test_task_by_id_and_unknown_or_unclaimed():
    p = build_task_payload("B", board(), commit="c1")
    assert p["task"]["id"] == "B"
    with pytest.raises(ValueError, match="unknown task"):
        build_task_payload("ZZ", board(), commit="c1")
    with pytest.raises(ValueError, match="no owner"):
        build_task_payload("D", board(), commit="c1")
    p = build_task_payload("D", board(), commit="c1", claim={"owner": "ana", "worktree": "/tmp/wt-D"})
    assert p["claim"]["owner"] == "ana" and p["claim"]["agent"] is None
    assert p["claim"]["worktree"] == "/tmp/wt-D"


def test_task_fields_normalized():
    t = claimed("B", ["A", "A"], scope=["src/B/", "src/B/"], suggested_model=None,
                budget={"max_tokens": 1000, "junk": 1}, network=True)
    p = build_task_payload(t, board(), commit="c1")
    assert p["task"]["depends_on"] == ["A"] and p["task"]["scope"] == ["src/B/"]
    assert p["task"]["suggested_model"] is None
    assert p["task"]["budget"] == {"max_tokens": 1000}
    assert p["task"]["permissions"]["network"] is True
    assert validate_next_task(p) == []


# -- sections -------------------------------------------------------------------

def test_memory_split_between_project_and_task():
    p = build_task_payload("B", board(), commit="c1")
    assert p["project_memory"] == ["Project wide lesson"]
    assert p["context"]["task_memory"] == ["Scoped lesson for B"]


def test_project_memory_and_rules_are_stable_across_tasks():
    b, c = build_task_payload("B", board(), commit="c1"), build_task_payload("C", board(), commit="c1")
    for key in ("schema_version", "rules", "project_memory", "library"):
        assert b[key] == c[key]
    prefix = lambda p: payload_json(p).split('"task"')[0]  # noqa: E731
    assert prefix(b) == prefix(c)


def test_deps_handoffs_use_card_and_flag_unfinished():
    p = build_task_payload("C", board(), commit="c1")
    hs = {h["task"]: h["summary"] for h in p["context"]["deps_handoffs"]}
    assert "a(x) -> int" in hs["A"] and "(by diego-codex)" in hs["A"]
    assert "NOT finished" in hs["B"]


def test_context_pack_is_graph_fallback(repo):
    p = build_task_payload("B", board(), root=repo)
    g = p["context"]["graph"]
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert g["index_commit"] == head
    assert "src/A/a.py" in g["slice"] and "def a(x: int) -> int" in g["slice"]
    assert g["impact"] == [] and g["modules"] == []
    assert validate_next_task(p) == []


def test_new_section_overrides_by_priority_without_touching_builder(repo):
    @register("test_graph", target="context.graph", budget=500, priority=50)
    def _g(ctx, budget):
        return {"index_commit": ctx.commit, "slice": "x" * 5000, "impact": ["src/B/b.py:b"],
                "modules": [{"path": "src/B/", "summary": "b stuff"}]}

    @register("test_library", target="library", budget=300, priority=50)
    def _l(ctx, budget):
        return [{"id": f"L{i}", "kind": "pitfall", "title": "t", "body": "b" * 100} for i in range(10)]
    try:
        p = build_task_payload("B", board(), root=repo)
        assert p["context"]["graph"]["impact"] == ["src/B/b.py:b"]
        assert size(p["context"]["graph"]) <= 500  # trimmed to the section budget
        assert 0 < len(p["library"]) < 10 and size(p["library"]) <= 300
        assert validate_next_task(p) == []
    finally:
        unregister("test_graph")
        unregister("test_library")


def test_broken_section_is_skipped_and_fallback_used(repo):
    @register("test_boom", target="context.graph", budget=500, priority=99)
    def _boom(ctx, budget):
        raise RuntimeError("boom")
    try:
        p = build_task_payload("B", board(), root=repo)
        assert "src/A/a.py" in p["context"]["graph"]["slice"]
    finally:
        unregister("test_boom")


def test_registry_shape():
    names = {s.name for s in sections()}
    assert {"rules", "project_memory", "task_memory", "deps_handoffs", "context_pack", "graph", "library"} <= names
    graph = [s.name for s in sections() if s.target == "context.graph"]
    assert graph.index("graph") < graph.index("context_pack")
    with pytest.raises(ValueError):
        register("bad", target="context.nope", budget=10)
    assert list(TARGETS)[:3] == ["rules", "project_memory", "library"]


# -- budget -----------------------------------------------------------------------

@pytest.mark.parametrize("total", [TOTAL_BUDGET, 4000])
def test_total_budget_holds_on_a_heavy_task(repo, monkeypatch, total):
    from core.payload import builder
    monkeypatch.setattr(builder, "TOTAL_BUDGET", total)
    huge = "lorem ipsum \"quoted\" " * 2000
    mem = [{"id": f"M{i}", "text": f"{i} {huge[:390]}", "paths": [] if i % 2 else ["src/B/"], "kinds": [],
            "source": "X", "at": ""} for i in range(40)]
    deps = [f"P{i}" for i in range(8)]
    parents = [task(d, "done", owner="o", handoff={"notes": huge}) for d in deps]
    big = claimed("B", deps, description=huge)
    data = {"tasks": parents + [big], "memory": mem}

    @register("test_big_lib", target="library", budget=1000, priority=50)
    def _l(ctx, budget):
        return [{"id": f"L{i}", "kind": "k", "title": "t", "body": huge[:500]} for i in range(20)]
    try:
        p = build_task_payload(big, data, root=repo)
    finally:
        unregister("test_big_lib")
    assert size(p) <= total
    assert validate_next_task(p) == []
    assert p["rules"] == RULES  # the stable prefix is never squeezed before task context
    assert p["task"]["description"].endswith("(truncated)")
    if total == TOTAL_BUDGET:
        assert len(p["context"]["deps_handoffs"]) == 8  # every dep keeps a (clipped) summary


def test_fit_keeps_shape():
    assert fit("abc", 100) == "abc"
    s = fit("x" * 1000, 50)
    assert size(s) <= 50 and s.endswith("(truncated)")
    assert fit(["a" * 10] * 10, 40) == ["a" * 10] * 2
    d = fit({"index_commit": "c", "slice": "y" * 3000, "impact": [], "modules": []}, 300)
    assert size(d) <= 300 and d["index_commit"] == "c"


# -- cache --------------------------------------------------------------------------

def test_cache_by_commit_and_task(store, repo, monkeypatch):
    from core.payload import registry
    sec = registry._REGISTRY["context_pack"]
    calls = []

    def counting(ctx, budget):
        calls.append(ctx.task["id"])
        return sec.build(ctx, budget)
    monkeypatch.setitem(registry._REGISTRY, "context_pack",
                        registry.Section(sec.name, sec.target, counting, sec.budget, sec.priority))

    p1 = build_task_payload("B", store=store, root=repo, commit="c1")
    p2 = build_task_payload("B", store=store, root=repo, commit="c1")
    assert p1 == p2 and calls == ["B"]                      # hit
    assert json.loads(store.get_meta("payload_cache:B"))["commit"] == "c1"
    build_task_payload("B", store=store, root=repo, commit="c2")
    assert calls == ["B", "B"]                              # new commit: rebuilt
    build_task_payload("C", store=store, root=repo, commit="c2")
    assert calls == ["B", "B", "C"]                         # other task: own entry
    build_task_payload("B", store=store, root=repo, commit="c2", use_cache=False)
    assert calls == ["B", "B", "C", "B"]
    store.upsert_memory({"id": "M900", "text": "new local lesson"})
    p3 = build_task_payload("B", store=store, root=repo, commit="c2")
    assert calls[-1] == "B" and len(calls) == 5             # board input changed: rebuilt
    assert "new local lesson" in p3["project_memory"]
    store.bump_memory_use("M900")
    build_task_payload("B", store=store, root=repo, commit="c2")
    assert len(calls) == 5                                  # usage counters don't bust it
    invalidate_cache(store, "B")
    assert store.get_meta("payload_cache:B") is None
    invalidate_cache(store)
    assert store.get_meta("payload_cache:C") is None
