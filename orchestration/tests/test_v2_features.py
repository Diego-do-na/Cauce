"""Unit tests for the context window features: memory, code map, prompt
order, continuation prompt, scope check, planner parsing, local config."""

from pathlib import Path

import yaml

import context_pack
import local_config
import memory
import plan
from prompt import RULES, build_prompt


def t(tid, **kw):
    base = {"id": tid, "title": f"title {tid}", "description": f"do {tid}", "scope": [f"src/{tid}/"],
            "depends_on": [], "status": "todo", "owner": None}
    base.update(kw)
    return base


def test_lessons_extracted_from_handoff():
    notes = "Built X.\n## Lessons\n* run pytest -q\n2. never import foo\n## Other\nignored\nLESSON: use uv"
    assert memory.extract_lessons(notes) == ["run pytest -q", "never import foo", "use uv"]


def test_memory_is_selective_and_deduplicated():
    data = {"tasks": []}
    memory.add_entry(data, "sandbox needs X", ["src/sandbox/"], ["backend"], "T1")
    memory.add_entry(data, "UI uses tailwind", ["web/"], ["frontend"], "T2")
    memory.add_entry(data, "project wide rule", [], [], "human")
    assert memory.add_entry(data, "Sandbox needs   X", ["src/sandbox/"], [], "T9") is None  # duplicate
    got = [e["text"] for e in memory.relevant_memory(t("A", scope=["src/sandbox/run.py"]), data)]
    assert got[0] == "sandbox needs X" and "project wide rule" in got and "UI uses tailwind" not in got


def test_context_pack_lists_dependency_signatures(tmp_path):
    (tmp_path / "src" / "api").mkdir(parents=True)
    (tmp_path / "src" / "api" / "core.py").write_text(
        "LIMIT = 3\n\ndef ping(x: int) -> str:\n    return 'p'\n\ndef _hidden():\n    pass\n\n"
        "class Store(Base):\n    def get(self, k):\n        pass\n")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "App.tsx").write_text("export default function App(props: Props) {\n}\nexport const x = 1\n")
    data = {"tasks": [t("D", status="done", handoff={"files": ["src/api/core.py"]}),
                      t("A", depends_on=["D"], scope=["web/"])]}
    pack = context_pack.build_context_pack(data["tasks"][1], data, tmp_path)
    assert "def ping(x: int) -> str" in pack and "class Store(Base)" in pack and "_hidden" not in pack
    assert "web/App.tsx" in pack and "export default function App(props: Props)" in pack


def test_prompt_puts_stable_rules_first_and_task_last(tmp_path):
    data = {"tasks": [t("A")], "memory": [{"id": "M001", "text": "global lesson", "paths": [], "kinds": []}]}
    text = build_prompt(data["tasks"][0], data, root=tmp_path)
    assert text.startswith(RULES)
    assert text.index("global lesson") < text.index("# Your task: A")
    other = build_prompt(t("B"), {"tasks": [t("B")]})
    assert other.startswith(RULES)  # identical prefix across tasks: cacheable


def test_checkpoint_goes_into_fresh_prompt():
    task = t("A", checkpoint={"text": "done: parser. left: route"})
    assert "done: parser. left: route" in build_prompt(task, {"tasks": [task]})


def test_continuation_prompt_is_small(monkeypatch):
    import agent_cmd
    task = t("A", attempts=1, last_failure="boom", description="x" * 5000)
    short = agent_cmd.continuation_prompt(task)
    assert "boom" in short and len(short) < 1500 and "x" * 100 not in short


def test_outside_scope_ignores_lockfiles():
    from session import outside_scope
    assert outside_scope(["src/a.py", "package-lock.json", "web/x.ts", ".cauce-handoff.md"], ["src/"]) == ["web/x.ts"]


def test_plan_parsing_and_id_mapping():
    raw = 'Here you go:\n```json\n[{"key":"a","title":"Scaffold","scope":["src/"]},' \
          '{"key":"b","title":"API","scope":["src/api/x.py"],"depends_on":["a"],"tier":"heavy"}]\n```'
    tasks = plan.to_board(plan.parse_plan(raw), first_number=5)
    assert [x["id"] for x in tasks] == ["T005", "T006"] and tasks[1]["depends_on"] == ["T005"]
    assert tasks[1]["tier"] == "heavy"


def test_local_config_roundtrip(tmp_path, monkeypatch):
    f = tmp_path / "local.yaml"
    local_config.save_local({"owner": "Diego", "agents": ["claude", "agy"], "helper": "", "review": True}, f)
    cfg = local_config.load_local(f)
    assert cfg["agents"] == ["claude", "agy"] and cfg["review"] is True and cfg["_from_file"]
    assert yaml.safe_load(f.read_text())["owner"] == "Diego"
    monkeypatch.setattr(local_config, "installed_agents", lambda: ["claude", "copilot"])
    assert local_config.enabled_agents(cfg) == ["claude"]           # agy listed but not installed
    assert local_config.enabled_agents({"agents": None}) == ["claude", "copilot"]
