import router


def t(tid, **kw):
    base = {"id": tid, "title": tid, "description": "", "scope": [f"src/{tid}.py"], "depends_on": [],
            "status": "todo", "owner": None}
    base.update(kw)
    return base


PROFILES = {
    "agents": {
        "claude": {"cost": 4, "strengths": ["backend"], "models": {"light": "haiku", "standard": "sonnet", "heavy": "opus"}},
        "copilot": {"cost": 1, "strengths": ["frontend", "docs"], "models": {}, "effort": {"light": "low", "standard": "medium", "heavy": "high"}},
    },
    "weights": dict(router.DEFAULT_WEIGHTS),
}


def test_agent_of_handles_suffixes():
    assert router.agent_of("Diego-claude") == "claude"
    assert router.agent_of("Diego-cursor-agent") == "cursor-agent"
    assert router.agent_of("Diego-cursor") == "cursor-agent"
    assert router.agent_of("Diego_dona-agent") == "cursor-agent"
    assert router.agent_of("Diego") is None


def test_tiers_from_model_and_escalation():
    assert router.base_tier(t("A", suggested_model="haiku")) == "light"
    assert router.base_tier(t("A", suggested_model="opus")) == "heavy"
    assert router.base_tier(t("A", tier="heavy", suggested_model="haiku")) == "heavy"
    assert router.effective_tier(t("A", suggested_model="haiku", attempts=1)) == "standard"
    assert router.effective_tier(t("A", suggested_model="haiku", attempts=5)) == "heavy"


def test_kind_inference_ignores_boilerplate_tests():
    backend = t("A", scope=["src/pkg/ledger/", "tests/test_ledger.py"], description="pytest tests/test_ledger.py passes")
    assert router.task_kind(backend) == "backend"
    assert router.task_kind(t("B", scope=["web/Landing.tsx"])) == "frontend"
    assert router.task_kind(t("C", scope=["README.md"])) == "docs"
    assert router.task_kind(t("D", scope=["tests/test_x.py"])) == "tests"
    assert router.task_kind(t("E", scope=["Dockerfile", ".github/workflows/ci.yml"])) == "infra"
    assert router.task_kind(t("F", kind="data")) == "data"


def test_unlock_counts_are_transitive():
    data = {"tasks": [t("A"), t("B", depends_on=["A"]), t("C", depends_on=["B"]), t("D")]}
    counts = router.unlock_counts(data)
    assert counts["A"] == 2 and counts["B"] == 1 and counts["D"] == 0


def test_critical_path_beats_file_order():
    data = {"tasks": [t("A"), t("B"), t("C", depends_on=["B"]), t("D", depends_on=["C"])]}
    ranked, _ = router.rank_candidates(data, "x-claude", PROFILES)
    assert ranked[0]["task"]["id"] == "B"


def test_agents_get_tasks_that_fit_them():
    data = {"tasks": [t("API", scope=["src/api/x.py"]), t("UI", scope=["web/Page.tsx"])]}
    assert router.pick(data, "x-claude", PROFILES)["task"]["id"] == "API"
    assert router.pick(data, "x-copilot", PROFILES)["task"]["id"] == "UI"


def test_hard_rules_still_hold():
    data = {"tasks": [
        t("A", status="claimed", scope=["src/shared/"]),
        t("B", scope=["src/shared/x.py"]),             # overlaps claimed A
        t("C", agents=["copilot"]),                     # not for claude
        t("D", depends_on=["A"]),                       # dependency not done
        t("E", status="done"),
    ]}
    ranked, blocked = router.rank_candidates(data, "x-claude", PROFILES)
    assert ranked == []
    assert any("B" in b for b in blocked) and any("C" in b for b in blocked)


def test_fifo_escape_hatch(monkeypatch):
    monkeypatch.setenv("CAUCE_ROUTER", "fifo")
    data = {"tasks": [t("A"), t("B"), t("C", depends_on=["B"])]}
    assert router.pick(data, "x-claude", PROFILES)["task"]["id"] == "A"


def test_launch_settings_precedence(monkeypatch):
    task = t("A", suggested_model="haiku")
    assert router.launch_settings("claude", task, PROFILES, {})["model"] == "haiku"
    escalated = t("A", suggested_model="haiku", attempts=1)
    assert router.launch_settings("claude", escalated, PROFILES, {})["model"] == "sonnet"
    assert router.launch_settings("copilot", task, PROFILES, {})["effort"] == "low"
    assert router.launch_settings("copilot", task, PROFILES, {"CAUCE_COPILOT_MODEL": "gpt-x"})["model"] == "gpt-x"
    monkeypatch.setenv("CAUCE_CURSOR_CHEAP_MODEL", "cheap-1")
    assert router.launch_settings("cursor-agent", task, PROFILES, {})["model"] == "cheap-1"


def test_history_rewards_faster_agents():
    def done(tid, owner, minutes):
        return t(tid, status="done", owner=owner, scope=["src/api/x.py"],
                 claimed_at="2026-01-01T10:00:00+00:00", done_at=f"2026-01-01T10:{minutes:02d}:00+00:00")
    data = {"tasks": [done(f"F{i}", "x-claude", 5) for i in range(3)] + [done(f"S{i}", "x-copilot", 40) for i in range(3)]}
    speed = router.history_speed(data)
    assert speed[("claude", "backend")] > 0 > speed[("copilot", "backend")]


def test_real_profiles_file_loads():
    profiles = router.load_profiles()
    assert {"claude", "cursor-agent", "muse", "copilot", "agy"} <= set(profiles["agents"])
