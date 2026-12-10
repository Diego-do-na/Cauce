from prompt import build_prompt
from validate_board import check_board


def t(tid, **kw):
    base = {"id": tid, "title": f"title {tid}", "description": f"do {tid}", "scope": [f"src/{tid}.py"],
            "depends_on": [], "status": "todo", "owner": None}
    base.update(kw)
    return base


def test_prompt_carries_handoffs_parallel_work_and_retry():
    data = {"tasks": [
        t("A", status="done", agent="claude", handoff={"files": ["src/api.py"], "commits": ["feat: api"], "notes": "use api.get()"}),
        t("B", status="claimed", owner="x-copilot", scope=["web/"]),
        t("C", depends_on=["A"], attempts=1, last_failure="AssertionError boom", test_paths=["tests/test_c.py"]),
    ]}
    text = build_prompt(data["tasks"][2], data)
    assert "use api.get()" in text and "src/api.py" in text
    assert "B (x-copilot)" in text and "web/" in text
    assert "attempt 2" in text and "AssertionError boom" in text
    assert "tests/test_c.py" in text and ".cauce-handoff.md" in text


def test_prompt_flags_unfinished_dependencies():
    data = {"tasks": [t("A", status="claimed"), t("B", depends_on=["A"])]}
    assert "NOT finished yet" in build_prompt(data["tasks"][1], data)


def test_board_errors():
    data = {"tasks": [
        t("A", depends_on=["C"]), t("C", depends_on=["A"]),
        t("D", depends_on=["ZZZ"]), t("E", scope=[]), t("F", agents=["robot"]), t("F"),
    ]}
    errors, _ = check_board(data)
    joined = "\n".join(errors)
    assert "cycle" in joined and "ZZZ" in joined and "E has an empty scope" in joined
    assert "robot" in joined and "duplicate" in joined


def test_board_warns_on_parallel_overlap_only():
    data = {"tasks": [
        t("A", scope=["src/x/"]), t("B", scope=["src/x/y.py"]),           # parallel + overlap: warn
        t("C", scope=["web/"]), t("D", scope=["web/a.tsx"], depends_on=["C"]),  # ordered: fine
    ]}
    errors, warnings = check_board(data)
    assert not errors
    assert len(warnings) == 1 and "A and B" in warnings[0]
