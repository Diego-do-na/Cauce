"""B03: library delivery (core.library.deliver), the payload's library section
and the MCP `library` tool. Synthetic libraries in tmp dirs (validate.py copied
from the real one); no git, no MCP client."""

import importlib
import shutil
import sys
from pathlib import Path

import pytest

ORCH = Path(__file__).resolve().parents[1]
REPO = ORCH.parent
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

from core.contract import validate_next_task  # noqa: E402
from core.library import deliver  # noqa: E402
from core.mcp import backend, get, list_tools  # noqa: E402
from core.mcp.backend import Backend  # noqa: E402
from core.payload.registry import Ctx  # noqa: E402
from core.store import Store  # noqa: E402


def write(root, rid, kind, stack, tags, body="Cuerpo.\n"):
    d = root / "library" / f"{kind}s"
    d.mkdir(parents=True, exist_ok=True)
    fm = (f"---\nid: {rid}\nkind: {kind}\nstack: [{', '.join(stack)}]\ntags: [{', '.join(tags)}]\n"
          f'source_project: P\napproved_by: Diego\ncreated: "2026-12-18"\n---\n# Titulo {rid}\n\n{body}')
    (d / f"{rid}-x.md").write_text(fm)


@pytest.fixture
def root(tmp_path):
    (tmp_path / "library").mkdir()
    shutil.copy(REPO / "library" / "validate.py", tmp_path / "library" / "validate.py")
    write(tmp_path, "L001", "checklist", ["python", "pytest"], ["testing"])
    write(tmp_path, "L002", "pattern", ["rust"], ["onnx"])
    write(tmp_path, "L003", "template", ["python", "sqlite"], ["storage"], body="x" * 400)
    write(tmp_path, "L004", "postmortem", ["git"], ["workflow"])
    return tmp_path


def t(**kw):
    base = {"id": "T", "title": "t", "description": "", "scope": []}
    base.update(kw)
    return base


def ids(items):
    return [i["id"] for i in items]


def test_load_and_missing_library(root, tmp_path):
    assert ids(deliver.load_resources(root)) == ["L001", "L002", "L003", "L004"]
    assert deliver.load_resources(tmp_path / "nope") == []
    assert deliver.load_resources(None) == []


def test_invalid_resource_is_skipped(root):
    (root / "library" / "checklists" / "bad.md").write_text("no front matter")
    assert ids(deliver.load_resources(root)) == ["L001", "L002", "L003", "L004"]


def test_stack_inferred_from_scope_extension(root):
    got = deliver.deliver(root, t(scope=["orchestration/core/x.py"]))
    assert ids(got) == ["L001", "L003"] and "L002" not in ids(got)
    assert got[0]["stack"] == ["python", "pytest"]


def test_stack_inferred_from_text_and_tags_rank(root):
    got = deliver.deliver(root, t(title="Modelo rust", description="export onnx testing"))
    assert ids(got)[0] == "L002"  # stack(3)+tag(1) beats L001's tag-only match


def test_nothing_matches_gives_empty(root):
    assert deliver.deliver(root, t(title="css", scope=["a.css"])) == []


def test_kind_filter_strict_and_explicit_stack_overrides(root):
    assert ids(deliver.deliver(root, None, stack=["python"], kind="template")) == ["L003"]
    assert ids(deliver.deliver(root, t(scope=["a.py"]), stack=["rust"])) == ["L002"]
    assert ids(deliver.deliver(root, None, tags=["workflow"])) == ["L004"]


def test_limit_and_determinism(root):
    a = deliver.deliver(root, None, stack=["python"], limit=1)
    assert len(a) == 1
    assert a == deliver.deliver(root, None, stack=["python"], limit=1)


def test_budget_skips_big_but_keeps_small(root):
    full = deliver.deliver(root, None, stack=["python"])
    big = next(i for i in full if i["id"] == "L003")
    import json
    small_only = deliver.deliver(root, None, stack=["python"],
                                 budget=len(json.dumps(big)) - 1)
    assert ids(small_only) == ["L001"]
    assert deliver.deliver(root, None, stack=["python"], budget=5) == []


def test_index_version_changes_with_content(root):
    v1 = deliver.index_version(root)
    write(root, "L005", "checklist", ["python"], ["x"])
    assert deliver.index_version(root) != v1


def test_real_library_items_are_contract_valid():
    items = deliver.deliver(REPO, t(scope=["a.py"], title="tests pytest"))
    assert items and all(set(i) == {"id", "kind", "title", "body", "stack"} for i in items)


def test_section_registered_and_returns_items(root):
    sec = importlib.import_module("core.payload.sections.library")
    ctx = Ctx(task=t(scope=["a.py"]), data={"tasks": []}, root=root, commit="c")
    out = sec.build(ctx, 3000)
    assert out and "L001" in ids(out)
    assert sec.build(Ctx(task=t(title="css"), data={"tasks": []}, root=root, commit="c"), 3000) is None
    from core.payload import registry
    registry.load_sections()
    s = registry._REGISTRY["library"]
    assert s.cache_key(ctx) == deliver.index_version(root)


def test_payload_library_validates(tmp_path, root):
    from core.payload import build_task_payload
    task = {"id": "T", "title": "tests", "description": "d", "scope": ["a.py"],
            "depends_on": [], "test_paths": [], "suggested_model": "sonnet", "status": "claimed",
            "owner": "o", "branch": "task/T", "claimed_at": "2026-12-18T05:00:00+00:00"}
    data = {"tasks": [task], "memory": []}
    p = build_task_payload(task, data, root=root, commit="abc", use_cache=False)
    validate_next_task(p)
    assert "L001" in ids(p["library"])


# -- MCP tool ------------------------------------------------------------------

@pytest.fixture
def be(tmp_path, root):
    st = Store.open(tmp_path / "s.db", tasks_file=tmp_path / "missing.yaml", rebuild=False)
    st.sync_from_data({"tasks": [{"id": "T", "title": "rust onnx", "description": "", "scope": ["m.rs"],
                                  "depends_on": [], "test_paths": [], "status": "todo"}], "memory": []})
    prev = backend.use(Backend(store=st, root=root, runner=lambda *a: None, owner="t"))
    yield backend.get()
    backend.use(prev)
    st.close()


def test_tool_registered_and_queries(be):
    assert "library" in {x.name for x in list_tools()} and get("library").description
    out = get("library").fn(stack=["python"], limit=1)
    assert out["count"] == 1 and set(out["items"][0]) == {"id", "kind", "title", "body", "stack"}
    assert ids(get("library").fn(kind="postmortem", tags=["workflow"])["items"]) == ["L004"]


def test_tool_infers_from_task_and_validates_input(be):
    assert ids(get("library").fn(task_id="T")["items"]) == ["L002"]
    with pytest.raises(ValueError):
        get("library").fn()
    with pytest.raises(ValueError):
        get("library").fn(task_id="NOPE")
