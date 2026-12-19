"""End to end in external target mode with real git: add, claim (router),
work + handoff, finish (merge), next prompt carries the handoff, failing
tests record an attempt, release and resume."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def sh(cmd, cwd, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)


@pytest.fixture()
def target(tmp_path):
    origin = tmp_path / "origin.git"
    repo = tmp_path / "cauce-e2e-fixture-repo"
    sh(["git", "init", "-q", "--bare", "-b", "main", str(origin)], tmp_path)
    sh(["git", "clone", "-q", str(origin), str(repo)], tmp_path)
    for args in (["config", "user.email", "t@t"], ["config", "user.name", "T"], ["checkout", "-q", "-b", "main"]):
        sh(["git", *args], repo)
    (repo / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-qm", "init"], repo)
    sh(["git", "push", "-q", "-u", "origin", "main"], repo)
    board_dir = SCRIPTS.parent / "boards" / repo.name
    env = {k: v for k, v in os.environ.items() if not k.startswith("CAUCE_")}
    env = dict(env, CAUCE_TARGET_REPO=str(repo), GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@t")
    # Empty (not absent): common.py's load_dotenv never overrides an existing
    # variable, so a real webhook in orchestration/.env stays silent in tests.
    env.update(DISCORD_WEBHOOK_URL="", DISCORD_BOT_TOKEN="", CAUCE_ROUTER="router", CAUCE_NO_DOTENV="1")
    # Same interpreter as the suite: a bare `pytest` is not on PATH under `.venv/bin/python -m pytest`.
    env["CAUCE_TEST_CMD"] = f"{sys.executable} -m pytest"
    yield repo, env, board_dir
    import shutil
    shutil.rmtree(board_dir, ignore_errors=True)


def run(script, *args, env, ok=True):
    r = sh([sys.executable, str(SCRIPTS / script), *args], SCRIPTS.parent, env)
    if ok:
        assert r.returncode == 0, r.stdout + r.stderr
    return r


def board(board_dir):
    return {t["id"]: t for t in yaml.safe_load((board_dir / "tasks.yaml").read_text())["tasks"]}


def test_full_cycle(target):
    repo, env, board_dir = target
    if board_dir.exists():
        import shutil
        shutil.rmtree(board_dir)
    run("add_task.py", "--title", "API", "--description", "api", "--scope", "src/api/", env=env)
    run("add_task.py", "--title", "API tests", "--description", "t", "--scope", "tests/test_api.py",
        "--depends-on", "T001", "--test-path", "tests/test_api.py", env=env)
    run("validate_board.py", env=env)

    out = run("claim_task.py", "--owner", "me-claude", env=env).stdout
    assert "Claimed T001" in out and "route:" in out
    wt = repo.parent / "cauce-e2e-fixture-repo-task-T001"
    (wt / "src" / "api").mkdir(parents=True)
    (wt / "src" / "api" / "__init__.py").write_text("def ping():\n    return 'pong'\n")
    sh(["git", "add", "-A"], wt)
    sh(["git", "commit", "-qm", "feat: ping"], wt)
    (wt / ".cauce-handoff.md").write_text("ping() lives in src/api\n")
    assert sh(["git", "status", "--porcelain"], wt).stdout.strip() == ""  # handoff file is ignored
    run("finish_task.py", "--task-id", "T001", env=env)
    b = board(board_dir)
    assert b["T001"]["status"] == "done" and "ping() lives" in b["T001"]["handoff"]["notes"]
    assert "src/api/__init__.py" in b["T001"]["handoff"]["files"]

    run("claim_task.py", "--owner", "me-copilot", env=env)
    prompt = run("agent_cmd.py", "--agent", "copilot", "--task", "T002", "--print", env=env).stdout
    assert "ping() lives in src/api" in prompt and "--reasoning-effort low" in prompt

    wt2 = repo.parent / "cauce-e2e-fixture-repo-task-T002"
    (wt2 / "tests").mkdir()
    (wt2 / "tests" / "test_api.py").write_text("def test_x():\n    assert False, 'nope'\n")
    sh(["git", "add", "-A"], wt2)
    sh(["git", "commit", "-qm", "test"], wt2)
    r = run("finish_task.py", "--task-id", "T002", env=env, ok=False)
    assert r.returncode != 0
    b = board(board_dir)
    assert b["T002"]["attempts"] == 1 and "nope" in b["T002"]["last_failure"]
    retry = run("agent_cmd.py", "--agent", "copilot", "--task", "T002", "--print", env=env).stdout
    assert "attempt 2" in retry and "--reasoning-effort medium" in retry

    run("task_event.py", "release", "T002", env=env)
    out = run("claim_task.py", "--owner", "me-claude", env=env).stdout
    assert "resuming existing worktree" in out
    (wt2 / "tests" / "test_api.py").write_text("def test_x():\n    assert True\n")
    sh(["git", "commit", "-qam", "fix"], wt2)
    run("finish_task.py", "--task-id", "T002", env=env)
    assert board(board_dir)["T002"]["status"] == "done"
    assert "merge: T002" in sh(["git", "log", "--oneline", "-3", "main"], repo).stdout


FAKE_CLAUDE = """#!/usr/bin/env bash
if [ "${1:-}" = "--help" ]; then echo "Usage: claude [options]  -p, --print  --continue  --model <m>"; exit 0; fi
for a in "$@"; do if [ "$a" = "-p" ]; then echo "VERDICT: OK"; echo "card: use ping() from src/api"; exit 0; fi; done
echo "interactive"
"""


def _machine(tmp_path, name, repo, extra_env):
    """A second machine = its own copy of Cauce (own boards/, local.yaml, cache)."""
    import shutil
    home = tmp_path / name / "orchestration"
    shutil.copytree(SCRIPTS.parent, home, ignore=shutil.ignore_patterns(
        "boards", ".venv", "tests", "local.yaml", ".env", "__pycache__", "_mirror"))
    local = tmp_path / name / "local.yaml"
    local.write_text("owner: %s\nagents: [claude]\nhelper: claude\nreview: true\ndistill: true\nresume: true\n" % name)
    env = dict(extra_env, CAUCE_LOCAL_FILE=str(local), XDG_CACHE_HOME=str(tmp_path / name / "cache"))
    return home / "scripts", env


def test_shared_board_two_machines_with_helper(target, tmp_path):
    repo, env, _ = target
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "claude").write_text(FAKE_CLAUDE)
    (fakebin / "claude").chmod(0o755)
    base = dict(env, CAUCE_SHARED_BOARD="1", PATH=f"{fakebin}:{env['PATH']}")
    a_scripts, a_env = _machine(tmp_path, "ana", repo, base)
    # machine B works on its own clone of the same origin
    origin = repo.parent / "origin.git"
    repo_b = tmp_path / "b" / repo.name
    repo_b.parent.mkdir()
    sh(["git", "clone", "-q", str(origin), str(repo_b)], tmp_path)
    for args in (["config", "user.email", "b@b"], ["config", "user.name", "B"]):
        sh(["git", *args], repo_b)
    b_scripts, b_env = _machine(tmp_path, "beto", repo_b, dict(base, CAUCE_TARGET_REPO=str(repo_b)))

    def run_on(scripts, e, script, *args, ok=True):
        r = sh([sys.executable, str(scripts / script), *args], scripts.parent, e)
        if ok:
            assert r.returncode == 0, r.stdout + r.stderr
        return r

    # A creates the team board and a task; B sees it through origin's cauce/board branch
    run_on(a_scripts, a_env, "add_task.py", "--title", "API", "--description", "api", "--scope", "src/api/")
    assert "cauce/board" in sh(["git", "ls-remote", "--heads", str(origin)], tmp_path).stdout
    run_on(b_scripts, b_env, "add_task.py", "--title", "UI", "--description", "ui", "--scope", "web/",
           "--depends-on", "T001")
    status = run_on(a_scripts, a_env, "board_status.py").stdout
    assert "0/2 done" in status and "team board" in status

    # A claims T001 (B's claim of it would now be refused), works, leaves a lesson
    run_on(a_scripts, a_env, "claim_task.py", "--owner", "ana-claude")
    r = run_on(b_scripts, b_env, "claim_task.py", "--owner", "beto-claude", ok=False)
    assert r.returncode != 0  # T002 waits on T001, nothing else is free
    wt = repo.parent / f"{repo.name}-task-T001"
    (wt / "src" / "api").mkdir(parents=True)
    (wt / "src" / "api" / "__init__.py").write_text("def ping() -> str:\n    return 'pong'\n")
    (wt / "web").mkdir()
    (wt / "web" / "stray.ts").write_text("x")
    sh(["git", "add", "-A"], wt)
    sh(["git", "commit", "-qm", "feat: ping"], wt)
    (wt / ".cauce-handoff.md").write_text("ping() in src/api\n## Lessons\n* always return str from ping\n")
    summary = run_on(a_scripts, dict(a_env, CAUCE_NO_REVIEW="0"), "session.py", "summary", "T001", "--after-session").stdout
    assert "OUTSIDE SCOPE (1): web/stray.ts" in summary and "VERDICT: OK" in summary and "1 lessons" in summary
    strict = run_on(a_scripts, dict(a_env, CAUCE_SCOPE_STRICT="1"), "finish_task.py", "--task-id", "T001", ok=False)
    assert strict.returncode != 0 and "outside its scope" in strict.stdout
    sh(["git", "rm", "-q", "web/stray.ts"], wt)
    sh(["git", "commit", "-qm", "drop stray"], wt)
    out = run_on(a_scripts, a_env, "finish_task.py", "--task-id", "T001").stdout
    assert "interface card" in out and "1 lesson(s)" in out

    # B pulls the team board: claims T002 and its prompt carries A's card, lesson and code map
    run_on(b_scripts, b_env, "claim_task.py", "--owner", "beto-claude")
    prompt = run_on(b_scripts, b_env, "agent_cmd.py", "--agent", "claude", "--task", "T002", "--print").stdout
    assert "card: use ping() from src/api" in prompt
    assert "always return str from ping" in prompt
    assert "def ping() -> str" in prompt
    resumed = run_on(b_scripts, b_env, "agent_cmd.py", "--agent", "claude", "--task", "T002", "--print", "--resume")
    assert "claude --continue" in resumed.stdout and "resuming previous session" in resumed.stderr
    assert "Working rules" not in resumed.stdout  # resumed sessions only get the delta
